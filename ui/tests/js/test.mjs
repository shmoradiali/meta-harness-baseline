// Drives the page's own modules in node, with a minimal DOM (dom.mjs) and API answers recorded from a real
// paused run (fixtures/: /api/state, /api/plan, /api/config, /api/ledger, /api/problems, /api/problem, made with
// stand-in models). It checks what the Start and Continue dialogs send, and what the Overview, the Problems page
// and the ledger show; the problems added to a started run (Continue's confirmation, the Overview's card and its
// buttons) are tested after that, on copies of the fixtures changed in the test itself. The last section draws the
// pages and dialogs again and checks that nothing a person can read says "student": the role is called "base model".
// Run it with `node ui/tests/js/test.mjs`; ui/tests/test_js.py runs it when node is there.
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
  answers['/api/usage'] = { totals: { total: { calls: 0 } }, in_flight: [], limits: null, memory: null };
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
  // The same run while a search works on it: running, with Pause (stop and save).
  store.store.run = { ...clone(data.state), live: true, run: { ...clone(data.state.run), paused: null, stop_after: 2 } };
  overview.update('state');
  const live = container.textContent;
  assert.match(live, /This run pauses once round 2 is complete, as requested/);
  assert.ok(buttonsOf(container).some((b) => b.textContent === 'Pause (stop and save)'));
  assert.ok(!buttonsOf(container).some((b) => b.textContent === 'Stop'));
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

// ------------------------------------------------------------------ tokens, the weekly limit and memory (no money)
const usage = await import(UI + 'usage.js');
const live = load('usage.json');  // An /api/usage answer made from a copy of a real run in flight (old-format round 1).

await run('Token weights and the breakdown follow the price_* ratios (D2), with 1 / 0.1 / 1.25 / 5 when input is 0', async () => {
  assert.deepEqual(usage.weightsOf({ price_input: 10, price_cached_input: 1, price_cache_write: 12.5, price_output: 50 }),
    { fresh_input: 1, cached_input: 0.1, cache_write: 1.25, output: 5 });
  assert.deepEqual(usage.weightsOf({ input: 0, cached_input: 3, cache_write: 3, output: 3 }), usage.FALLBACK_WEIGHTS);
  // The first call of the live run: Codex reports input and output inclusively.
  const tokens = usage.breakdown({ input: 1057947, cached: 962944, cache_write: 0, output: 26166, reasoning: 15462 }, usage.weightsOf({ input: 10, cached_input: 1, cache_write: 12.5, output: 50 }));
  assert.deepEqual(tokens, { fresh_input: 95003, cached_input: 962944, cache_write: 0, output: 10704, reasoning: 15462, total: 1084113, weighted: 95003 + 96294.4 + 130830 });
  assert.equal(usage.tokensOf({ usage: { input: 10, cached: 0, cache_write: 0, output: 4, reasoning: 1 } }).output, 3);
  assert.equal(usage.tokensOf({ tokens: { weighted: 7 } }).weighted, 7);
  assert.equal(usage.tokensOf({ usage: null }), null);
});

await run('A call in flight is never a bare 0: an estimate, labelled as such', async () => {
  for (const call of live.usage.in_flight) {
    const words = usage.liveText(call.live);
    assert.match(words, /^at least [0-9.]+[KM]? tokens \(estimate\)/, words);
    assert.doesNotMatch(words, /^at least 0 tokens/);
  }
  assert.match(usage.liveText(null), /no event yet/);
  assert.match(usage.liveText({ tokens: { total: 0 }, steps: {} }), /just started/);
  assert.match(usage.liveText({ tokens: { total: 9000 }, steps: { model_steps: 4, commands: 2, searches: 1, edits: 1 } }), /9K tokens \(estimate\) · 4 model steps \(2 commands, 1 search, 1 file edit\)/);
});

await run('The weekly limit in words: points, reset, spent since the start, burn rate, projection, account-wide', async () => {
  const summary = usage.limitSummary(live.usage.limits, live.usage.now);
  assert.equal(summary.headline, 'Codex weekly limit: 12 points used');
  const words = summary.lines.join(' ');
  assert.match(words, /Spent since the run started, account-wide: 10 points \(from 2 points, an estimate/);
  assert.match(words, /Account pace: 13 points an hour \(last 30 minutes\)/);
  assert.match(words, /At the account's pace the limit is reached in /);
  assert.match(words, /Account-wide/);
  assert.ok(summary.warnings.some((text) => /before the window resets/.test(text)), summary.warnings.join('|'));
  assert.match(usage.limitSummary({ missing: true }, 0).lines[0], /not on PATH/);
  assert.match(usage.claudeSummary({ seven_day: 0.63, five_hour: 0.03, age: 120 }), /7-day: 63% used, 5-hour: 3%/);
  assert.equal(usage.claudeSummary(null), null);
});

await run('A call whose CLI has printed nothing: its prompt is not counted, and after two minutes a possible startup stall', async () => {
  const now = 1791133000;
  const quiet = { silent: true, prompt_tokens: 1630, tokens: { input: 0, output: 0, reasoning: 0, total: 0 }, steps: {} };
  assert.match(usage.liveText(quiet, now - 22 * 60, now), /^no output from the CLI for 22m 00s: its prompt \(about 1\.63K tokens\) is not known to be sent yet; possibly a startup stall$/);
  assert.equal(usage.silence(quiet, now - 22 * 60, now).stalled, true);
  assert.equal(usage.silence(quiet, now - 60, now).stalled, false);
  assert.doesNotMatch(usage.liveText(quiet, now - 60, now), /stall|at least/);
  assert.equal(usage.silence({ ...quiet, silent: false }, now - 9999, now), null);
});

await run('Who used the weekly window: this run, the other Codex sessions and the rest, as estimates', async () => {
  const limits = { pauses_supported: false, attribution: {
    estimated: true, credits_per_point: 330, basis: 'plan default', plan: 'pro', run_credits: 371, run_points: 1.12, run_in_flight_credits: 6.2, run_in_flight_points: 0.02,
    run_unpriced_calls: 0, pending: false, unexplained_points: 2.87, measured_credits_per_point: 274.3, burn_run_per_hour: 0.484, projected_full_at_run: 1791738548,
    other: { credits: 4285.2, points: 12.99, threads: 16, groups: [{ where: 'the Codex desktop app', model: 'gpt-6-astra', effort: 'ultra', folders: ['/Users/u/Documents/Codex/x'], threads: 9, subagents: 7, requests: 980, credits: 4284.1, last: 1791133159 }] } } };
  const found = usage.attributionSummary(limits, 1791136000);
  const words = found.lines.join(' ');
  assert.match(words, /^This run: ~371 credits \(~1\.1 points\) in its finished Codex calls, and at least ~6 credits/);
  assert.match(words, /Other Codex sessions on this account: ~4,285 credits \(~13\.0 points\) in 16 threads/);
  assert.match(words, /Not explained by either: ~2\.9 points/);
  assert.match(words, /This run's own pace: ~0\.5 points an hour; alone it would use up the window in /);
  assert.match(words, /330 credits a point \(plan default, plan pro\); measured since the run started: about 274/);
  assert.match(found.others[0], /the Codex desktop app: 9 threads \(7 sub-agents\), gpt-6-astra · ultra, ~4,284 credits, newest request .* in \/Users\/u\/Documents\/Codex\/x/);
  assert.match(found.louder, /other Codex sessions/);
  assert.match(usage.limitConsequence(limits), /not the one next to this UI, so what a call that hits the limit does is not known here/);
  assert.match(usage.limitConsequence({ pauses_supported: true }), /pauses the whole run, goal threads included, with everything saved; Continue resumes it/);
  assert.doesNotMatch(usage.limitConsequence({ pauses_supported: true }), /waits|tried again|Retry now/);
  assert.equal(usage.limitConsequence({ pauses_supported: null }), '');
  assert.equal(usage.attributionSummary({ attribution: null }, 0), null);
  assert.doesNotMatch(words + found.others.join(' '), /\$|USD|dollar/i);
});

await run('Downsampling keeps at most 300 points with the first and the last', async () => {
  const points = Array.from({ length: 5000 }, (_, t) => ({ t }));
  const kept = usage.downsample(points);
  assert.equal(kept.length, 300);
  assert.equal(kept[0].t, 0);
  assert.equal(kept[kept.length - 1].t, 4999);
  assert.equal(usage.downsample(points.slice(0, 10)).length, 10);
});

await run('Money fields of a CLI record are left out of what the page shows', async () => {
  assert.deepEqual(usage.withoutMoney([{ usage: { input_tokens: 5 }, total_cost_usd: 0.4, modelUsage: { m: { costUSD: 1, inputTokens: 5 } } }]),
    [{ usage: { input_tokens: 5 }, modelUsage: { m: { inputTokens: 5 } } }]);
});

await run('The Overview of a run in flight: tokens by kind, in-flight estimate, weekly limit and memory; no money', async () => {
  const data = setup('paused.json');
  answers['/api/usage'] = live.usage;
  answers['/api/memory'] = live.episode;
  answers['/api/jobs'] = { jobs: [] };
  store.store.run = { ...clone(data.state), live: true };
  store.store.plan = data.plan;
  store.store.boot = load('boot.json');
  const container = document.createElement('div');
  await overview.render(container);
  await tick(); await tick();
  const words = container.textContent;
  assert.match(words, /Tokens used so far/);
  assert.match(words, /2\.63M weighted tokens/);
  assert.match(words, /In flight \(estimate\): at least 77\.4K tokens in 6 running calls/);
  assert.match(words, /Visible output/);
  assert.match(words, /Reasoning/);
  assert.match(words, /Codex weekly limit: 12 points used/);
  assert.match(words, /Run total (now|at the last sample)/);
  assert.doesNotMatch(words, /Running for0 ms/);
  assert.match(words, /768 MB/);
  assert.match(words, /Memory over time/);
  assert.match(words, /fewer weighted tokens/);
  assert.match(words, /less memory \(mean peak RAM\)/);
  assert.doesNotMatch(words, /\$|USD|dollar|cheaper|billed/i);
  // One harness run by role, and who held the memory at its peak.
  const select = find(container, (e) => e.tagName === 'SELECT' && e.attributes['aria-label'] === 'Harness run to show by role');
  select.value = live.usage.memory.episodes[0].solver;
  select.dispatch('change', { target: select });
  await tick(); await tick(); await tick();
  assert.match(container.textContent, /Memory by role/);
  assert.match(container.textContent, /Who holds the memory at the peak/);
  assert.match(container.textContent, /codex exec/);
  overview.dispose();
});

await run('A round that is running never shows 0 weighted: what its evaluations used so far, and the cells too', async () => {
  const data = setup('paused.json');
  const state = clone(data.state);
  const entry = state.run.rounds[0];
  const dirs = entry.cells.challenger.map((cell) => cell.dir);
  // As the live run's round 1 while it evaluates: nothing scored, the recorded totals all 0.
  Object.assign(entry, { state: 'evaluating', result: null, decision: null, scored: 0 });
  entry.totals = { challenger: { problems: 6, scored: 0, solved: 0, seconds: 0, seconds_solved: 0, tokens_weighted: 0, tokens_weighted_solved: 0, calls: 0, recorded: false } };
  entry.cells.challenger = entry.cells.challenger.map((cell) => ({ ...cell, state: 'solving', score: null, category: null, tokens: null, seconds: null, activity: '' }));
  state.run.current = { round: 1, stage: 'evaluate' };
  const evaluations = {};
  dirs.forEach((dir, index) => {
    evaluations[dir.split('/').slice(-3).join('/')] = { calls: 4, running: 1, weighted: 250000 + index, in_flight: { calls: 1, total: 9000 } };
  });
  answers['/api/usage'] = { ...clone(live.usage), totals: { ...clone(live.usage.totals), evaluations } };
  answers['/api/memory'] = live.episode;
  answers['/api/jobs'] = { jobs: [] };
  store.store.run = { ...state, live: true };
  store.store.plan = data.plan;
  store.store.boot = load('boot.json');
  const container = document.createElement('div');
  await overview.render(container);
  await tick(); await tick(); await tick();
  const words = container.textContent;
  assert.doesNotMatch(words, /(^|[^0-9.])0 weighted/);
  assert.match(words, /1\.5M weighted so far \+ ≥54K tokens in flight/);  // The round card: six evaluations.
  assert.match(words, /250K weighted so far \+ ≥9K tokens in flight/);  // A cell.
  assert.match(words, /No problem scored yet/);
  overview.dispose();
});

await run('The ledger shows tokens by kind and weighted tokens, a running call as an estimate, and no money', async () => {
  const data = setup('paused.json');
  const listing = clone(data.ledger);
  const running = listing.calls.find((call) => call.kind === 'student');
  Object.assign(running, { status: 'running', usage: null, tokens: null, live: live.usage.in_flight[0].live });
  answers['/api/ledger'] = listing;
  store.store.run = data.state;
  const container = document.createElement('div');
  await ledgerView.render(container, {});
  await tick(); await tick();
  const words = container.textContent;
  assert.match(words, /Weighted tokens/);
  assert.match(words, /In flight \(estimate\)/);
  assert.match(words, /Token weights applied/);
  assert.match(words, /≥ [0-9.]+K \(est\.\)/);
  assert.doesNotMatch(words, /\$|USD|dollar|Cost/);
  ledgerView.dispose();
});

// ------------------------------------------------------------------ the call and evaluation drawers
const callView = await import(UI + 'views/call.js');
const drawers = await import(UI + 'views/drawers.js');
const callDetail = (record) => ({ record, files: [], notes: [], prompt: 'prove it', response: '', settings: {}, access: { summary: [] },
  usage_raw: [{ usage: { input_tokens: 5 }, total_cost_usd: 0.47 }], warnings: null, stream: null, episode: { folder: '/x', tokens: { weighted: 1234, total: 5000 } } });

await run('A call drawer shows tokens by kind, weighted tokens and the weights, never money; a running call its estimate', async () => {
  setup('paused.json');
  const record = { id: 'c1', kind: 'student', status: 'ok', backend: 'codex', model: 'gpt-6.1-sol', path: '/x/call-001', sub: 'solver-001/call-001',
    usage: { input: 1057947, cached: 962944, cache_write: 0, output: 26166, reasoning: 15462, fresh: 95003, total: 1084113 },
    tokens: usage.breakdown({ input: 1057947, cached: 962944, cache_write: 0, output: 26166, reasoning: 15462 }, usage.FALLBACK_WEIGHTS),
    weights: usage.FALLBACK_WEIGHTS, weights_source: 'call' };
  for (const [open, name] of [[callView.openCall, 'call.js'], [drawers.openCall, 'drawers.js']]) {
    answers['/api/call'] = callDetail(record);
    answers['/api/call/timeline'] = { entries: [], total: 0 };
    open('c1');
    await tick(); await tick();
    const box = dialogs()[dialogs().length - 1];
    press(box, 'Tokens');
    await tick();
    const words = box.textContent;
    assert.match(words, /Visible output/, name);
    assert.match(words, /Reasoning/, name);
    assert.match(words, /322,127\.4|322,127/, name);
    assert.match(words, /×0\.1/, name);
    assert.doesNotMatch(words, /\$|USD|total_cost_usd|Cost/, name);
    box.close();
    answers['/api/call'] = callDetail({ ...record, status: 'running', usage: null, tokens: null, live: live.usage.in_flight[0].live });
    open('c1');
    await tick(); await tick();
    const running = dialogs()[dialogs().length - 1];
    assert.match(running.textContent, /in flight: at least [0-9.]+K tokens \(estimate\)/, name);
    running.close();
  }
});

await run('The evaluation drawer has a Memory tab: the peak, the samples by role and who held the memory', async () => {
  setup('paused.json');
  answers['/api/evaluation'] = {
    dir: '/m/harness1/problem_p1/evaluation_harness1_challenger', evaluation: { harness: 'harness1', problem_id: 'p1', role: 'challenger', comparison: 'harness1' },
    result: { score: 1, category: 'PASS', seconds: 100, calls: 3, usage: {} }, verdict: null, problem: 'S', solution: 'P', fixed_proof: '',
    tokens: { fresh_input: 1, cached_input: 2, cache_write: 0, output: 3, reasoning: 4, total: 10, weighted: 42 }, models: {}, memory_peak_mb: 139,
    solvers: [{ name: 'solver-001', dir: '/s', tokens: null, memory: live.episode, result: { status: 'ok' }, students: [], limits: {}, warnings: [], calls: [], work: [], log: '', log_bytes: 0 }],
    judges: [], judge_dir: null,
  };
  drawers.openEvaluation('/m/harness1/problem_p1/evaluation_harness1_challenger');
  await tick(); await tick();
  const box = dialogs()[dialogs().length - 1];
  assert.match(box.textContent, /42 weighted tokens \(10 tokens\)/);
  assert.match(box.textContent, /peak memory 139 MB/);
  press(box, 'Memory');
  await tick();
  assert.match(box.textContent, /Memory by role/);
  assert.match(box.textContent, /Who holds the memory at the peak/);
  assert.match(box.textContent, /Base model CLIs/);
  assert.doesNotMatch(box.textContent, /\$|USD/);
  box.close();
});

// ------------------------------------------------------------------ problems added to a started run
const ADDED = ['07_Naskrecki', '08_crossing_families'];
const STARTED = '2026-10-04T18:46:48+00:00';

// The paused run of paused.json whose problem folder holds two files the run does not list: run.py's resume check
// says so (added_problems), and new_problems that --accept-new-problems would let Continue go on.
function addedRun(change) {
  return setup('paused.json', (d) => {
    Object.assign(d.plan.resume, {
      can_resume: false, parts: ['benchmark'], runner_only: false, new_problems: true, added_problems: [...ADDED],
      differences: ADDED.map((id) => `problem set: ${id} was added`),
    });
    if (change) change(d);
  });
}

// What /api/state says add-problems did (run.added) and, while it runs, who it is.
const record = (status, extra) => ({ status, running: status === 'running', problems: [...ADDED], harness: 'harness1', pid: 43273, started: STARTED,
  ended: status === 'running' ? null : '2026-10-04T19:10:00+00:00', error: null, scores: null, ...extra });
const outsideProcess = { pid: 43273, started: 'Sun Oct  4 18:46:48 2026', command: '/usr/bin/python -B run.py add-problems --config workflows/workflow.local.yaml', config: 'workflows/workflow.local.yaml', here: true };

async function overviewWith(data) {
  answers['/api/usage'] = { totals: { total: { calls: 0 } }, in_flight: [], limits: null, memory: null };
  answers['/api/jobs'] = { jobs: [] };
  store.store.run = data.state;
  store.store.plan = data.plan;
  store.store.boot = load('boot.json');
  const container = document.createElement('div');
  await overview.render(container);
  return container;
}
const addedCard = (container) => find(container, (e) => e.tagName === 'SECTION' && e.dataset.card === 'added');
const labels = (node) => buttonsOf(node).map((b) => b.textContent);
const START = 'Evaluate the added problems now';
// The recorded fixtures are runs of local stand-in programs; these say the models are the real ones.
const realModels = (d) => {
  d.state.stand_ins = { proposer: false, target: false, target2: false, judge: false };
  d.context.stand_ins = { ...d.state.stand_ins };
};

await run('Problems were added: Continue asks first and sends --accept-new-problems; round 1 can be paused after again', async () => {
  const data = addedRun();
  const done = store.startSearch(true);
  const first = await dialog('Problems were added since this run started');
  assert.match(first.textContent, /2 problems were added to the problem folder after this run started: 07_Naskrecki and 08_crossing_families\./);
  assert.match(first.textContent, /Round 1 \(the seed harness\) will also be evaluated on them: evaluations that exist are reused, so nothing finished is redone\./);
  assert.match(first.textContent, /A finished round 1 is reopened/);
  assert.doesNotMatch(first.textContent, /runner code/);
  press(first, 'Include the new problems');
  const box = await dialog('Continue the run?');
  assert.match(box.textContent, /Round 1 is reopened first\./);
  assert.match(box.textContent, /It completes again over all 8 problems: the evaluations that exist are reused and 2 evaluations of the added problems still run\./);
  assert.match(box.textContent, /You accepted the 2 added problems for this run\./);
  assert.match(box.textContent, /Up to 14 harness runs/);  // The 2 rounds left take 6 each; round 1 takes the 2 added problems.
  // Round 1 completes again, so a pause after it can be asked for.
  const input = field(box, 'pauseAfter');
  input.value = '1';
  input.dispatch('input');
  assert.match(box.textContent, /1 round now, up to round 1 of 3, then a pause/);
  press(box, 'Continue');
  await done;
  assert.deepEqual(posted.map((p) => p.body), [{ kind: 'resume', config: data.context.path, accept_new_problems: true, stop_after: 1 }]);
});

await run('Problems were added: without a pause of its own the flag is all that is sent; declining sends nothing', async () => {
  const data = addedRun();
  let done = store.startSearch(true);
  press(await dialog('Problems were added since this run started'), 'Cancel');
  await done;
  assert.deepEqual(posted, []);
  done = store.startSearch(true);
  press(await dialog('Problems were added since this run started'), 'Include the new problems');
  press(await dialog('Continue the run?'), 'Continue');
  await done;
  assert.deepEqual(posted.map((p) => p.body), [{ kind: 'resume', config: data.context.path, accept_new_problems: true }]);
});

await run('Added problems that add-problems already evaluated are not counted again', async () => {
  const data = addedRun((d) => { d.state.run.added = record('done', { scores: { problems: 2, solved: 2 } }); });
  const done = store.startSearch(true);
  press(await dialog('Problems were added since this run started'), 'Include the new problems');
  const box = await dialog('Continue the run?');
  assert.match(box.textContent, /Round 1 is reopened first\./);
  assert.match(box.textContent, /the evaluations that exist are reused, so nothing is run again\./);
  assert.match(box.textContent, /Up to 12 harness runs/);  // Only the two rounds left: round 1's added problems are done.
  press(box, 'Continue');
  await done;
  assert.deepEqual(posted.map((p) => p.body), [{ kind: 'resume', config: data.context.path, accept_new_problems: true }]);
});

await run('Problems were added and the runner code changed: one dialog, and both flags', async () => {
  const data = addedRun((d) => {
    d.plan.resume.parts = ['benchmark', 'source'];
    d.plan.resume.differences.push('runner code: run.py was changed');
  });
  const done = store.startSearch(true);
  const first = await dialog('Problems were added and the runner code changed since this run started');
  assert.match(first.textContent, /2 problems were added/);
  assert.match(first.textContent, /Earlier rounds were evaluated with the old code\./);
  assert.match(first.textContent, /runner code: run\.py was changed/);
  assert.doesNotMatch(first.textContent, /problem set: 07_Naskrecki was added/);  // The problems are listed once.
  press(first, 'Accept both');
  const box = await dialog('Continue the run?');
  assert.match(box.textContent, /You accepted the 2 added problems for this run\./);
  assert.match(box.textContent, /You accepted the new runner code for this run\./);
  press(box, 'Continue');
  await done;
  assert.deepEqual(posted.map((p) => p.body), [{ kind: 'resume', config: data.context.path, accept_runner_changes: true, accept_new_problems: true }]);
});

await run('Added problems with something else changed: refused as before, with the differences listed', async () => {
  addedRun((d) => {
    Object.assign(d.plan.resume, { parts: ['config', 'benchmark'], new_problems: false,
      differences: ['settings: target.effort: max -> high', ...ADDED.map((id) => `problem set: ${id} was added`)] });
  });
  const done = store.startSearch(true);
  const box = await dialog('Cannot continue yet');
  assert.match(box.textContent, /settings: target\.effort: max -> high/);
  assert.match(box.textContent, /problem set: 07_Naskrecki was added/);
  assert.match(box.textContent, /Between rounds you may change/);
  press(box, 'Close');
  await done;
  assert.deepEqual(posted, []);
});

await run('Added problems after round 2 started cannot join: the dialog says so, as run.py does', async () => {
  addedRun((d) => { d.state.run.rounds[1].harness = 'harness2'; });
  const done = store.startSearch(true);
  const box = await dialog('Cannot continue yet');
  assert.match(box.textContent, /Problems can be added only before round 2 starts/);
  assert.match(box.textContent, /07_Naskrecki and 08_crossing_families would need a new run/);
  press(box, 'Close');
  await done;
  assert.deepEqual(posted, []);
});

await run('A run that takes a sample each round keeps round 1: the added problems join the later draws', async () => {
  const data = addedRun((d) => { d.plan.config.benchmark.batch_size = 3; });
  const done = store.startSearch(true);
  const first = await dialog('Problems were added since this run started');
  assert.match(first.textContent, /random sample each round, so round 1 stays as it is/);
  assert.doesNotMatch(first.textContent, /reopened/);
  press(first, 'Include the new problems');
  const box = await dialog('Continue the run?');
  assert.doesNotMatch(box.textContent, /Round 1 is reopened/);
  assert.match(box.textContent, /Round 1 is complete|Round 1 is already complete|Pause after round/);
  press(box, 'Continue');
  await done;
  assert.deepEqual(posted.map((p) => p.body), [{ kind: 'resume', config: data.context.path, accept_new_problems: true }]);
});

await run('While add-problems runs, Continue is refused with a clear sentence (a process outside the UI, or a job of this UI)', async () => {
  for (const [name, change] of [
    ['outside', (d) => { d.state.run.added = record('running'); d.state.external_added = [outsideProcess]; }],
    ['job', (d) => { d.state.run.added = record('running'); d.state.added_job = { id: 'j9', kind: 'add_problems', status: 'running', pid: 777, command_line: 'python run.py add-problems' }; }],
    ['starting', (d) => { d.state.added_job = { id: 'j9', kind: 'add_problems', status: 'running', pid: 777 }; }],
  ]) {
    addedRun(change);
    const done = store.startSearch(true);
    const box = await dialog('Cannot continue yet');
    assert.match(box.textContent, /still being evaluated by a separate process/, name);
    assert.match(box.textContent, /Continue is available when it ends/, name);
    assert.match(box.textContent, /Problems 07_Naskrecki and 08_crossing_families are still being evaluated by a separate process; Continue is available when it ends\./, name);
    assert.match(box.textContent, /\(Its PID is \d+\.\)/, name);
    press(box, 'Close');
    await done;
    assert.deepEqual(posted, [], name);
  }
  // A plain Continue (nothing added) is refused too: run.py refuses every search while it holds the lock.
  setup('paused.json', (d) => { d.state.run.added = record('running'); d.state.external_added = [outsideProcess]; });
  const done = store.startSearch(true);
  press(await dialog('Cannot continue yet'), 'Close');
  await done;
  assert.deepEqual(posted, []);
});

await run('The Overview card of added problems: hidden when there is nothing to say, else what happens and what can be done', async () => {
  let container = await overviewWith(setup('paused.json'));
  assert.equal(addedCard(container).hidden, true);
  overview.dispose();

  // Before it ran: the problems the folder holds and the run does not list, and the button.
  container = await overviewWith(addedRun());
  let card = addedCard(container);
  assert.equal(card.hidden, false);
  assert.match(card.textContent, /not evaluated yet/);
  assert.match(card.textContent, /2 problems were added to the problem folder after this run started\./);
  assert.match(card.textContent, /Continue includes them after a confirmation/);
  assert.match(card.textContent, /07_Naskrecki, 08_crossing_families/);
  assert.deepEqual(labels(card), [START]);
  overview.dispose();

  // Running outside this UI: a Stop button and the clock, no way to start another.
  let data = addedRun((d) => { d.state.run.added = record('running'); d.state.external_added = [outsideProcess]; d.state.now = Date.parse(STARTED) / 1000 + 252; });
  container = await overviewWith(data);
  card = addedCard(container);
  assert.match(card.textContent, /running/);
  assert.match(card.textContent, /Evaluating 2 added problems with harness1 in a separate process\./);
  assert.match(card.textContent, /It was started outside the UI \(a terminal, say\)\./);
  assert.match(card.textContent, /running for 4m 12s/);
  assert.match(card.textContent, /weekly-limit share below grows faster/);
  assert.match(card.textContent, /Continue is not available, until it ends/);
  assert.deepEqual(labels(card), ['Pause (stop and save)']);
  overview.dispose();

  // Started from this UI.
  data = addedRun((d) => { d.state.run.added = record('running'); d.state.added_job = { id: 'j9', kind: 'add_problems', status: 'running', pid: 777 }; });
  container = await overviewWith(data);
  assert.match(addedCard(container).textContent, /It was started from this UI\./);
  assert.deepEqual(labels(addedCard(container)), ['Pause (stop and save)']);
  overview.dispose();

  // A job that has only just started: the record on disk is an earlier attempt's, the clock is the job's.
  const began = Date.parse(STARTED) / 1000 + 3600;
  data = addedRun((d) => {
    d.state.run.added = record('failed', { error: 'an earlier attempt failed' });
    d.state.added_job = { id: 'j9', kind: 'add_problems', status: 'running', pid: 777, started_at: began };
    d.state.now = began + 12;
  });
  container = await overviewWith(data);
  card = addedCard(container);
  assert.match(card.textContent, /Evaluating 2 added problems with round 1's harness in a separate process\./);
  assert.match(card.textContent, /running for 12 s/);
  assert.doesNotMatch(card.textContent, /an earlier attempt failed|3h/);
  assert.deepEqual(labels(card), ['Pause (stop and save)']);
  overview.dispose();

  // Finished: the sentence that Continue will include them, no button, and what it found.
  data = addedRun((d) => { d.state.run.added = record('done', { scores: { problems: 2, solved: 1 } }); });
  container = await overviewWith(data);
  card = addedCard(container);
  assert.match(card.textContent, /evaluated/);
  assert.match(card.textContent, /2 added problems evaluated: solved 1 of 2\./);
  assert.match(card.textContent, /Continue will include them: round 1 is reopened and completes over the whole problem set, reusing these evaluations, so nothing is run twice\./);
  assert.match(card.textContent, /took 23m 12s/);
  assert.deepEqual(labels(card), []);
  overview.dispose();

  // The server also gives it at the top of the state (the same as run.added): either is read.
  data = addedRun((d) => { d.state.added = record('done', { scores: { problems: 2, solved: 2 } }); });
  container = await overviewWith(data);
  assert.match(addedCard(container).textContent, /2 added problems evaluated: solved 2 of 2\./);
  overview.dispose();

  // Failed, and stopped: what is known, and Evaluate again.
  data = addedRun((d) => { d.state.run.added = record('failed', { error: 'Target failed; resume to retry. call-007 failed: provider down' }); });
  container = await overviewWith(data);
  card = addedCard(container);
  assert.match(card.textContent, /The evaluation of the added problems failed\. Target failed; resume to retry\. call-007 failed: provider down/);
  assert.match(card.textContent, /What it finished is kept; starting it again redoes only what is missing\./);
  assert.deepEqual(labels(card), ['Evaluate again']);
  overview.dispose();
  data = addedRun((d) => { d.state.run.added = record('failed', { error: '' }); });
  container = await overviewWith(data);
  assert.match(addedCard(container).textContent, /interrupted/);
  assert.match(addedCard(container).textContent, /The evaluation of the added problems was interrupted\. It was stopped before it finished/);
  assert.doesNotMatch(addedCard(container).textContent, /added problems failed/);
  assert.deepEqual(labels(addedCard(container)), ['Evaluate again']);
  overview.dispose();
  data = addedRun((d) => { d.state.run.added = record('stopped', { ended: null }); });
  container = await overviewWith(data);
  card = addedCard(container);
  assert.match(card.textContent, /stopped without finishing\. Its process \(PID 43273\) is gone: it was stopped, or it died\./);
  assert.deepEqual(labels(card), ['Evaluate again']);
  overview.dispose();

  // A start that run.py refused, with no record of its own: the reason.
  data = addedRun((d) => { d.state.added_diagnosis = { summary: 'Error: needs benchmark.batch_size: 0', hints: ['With a random sample per round there is nothing to evaluate ahead.'] }; });
  container = await overviewWith(data);
  assert.match(addedCard(container).textContent, /The last attempt did not run: Error: needs benchmark\.batch_size: 0/);
  assert.match(addedCard(container).textContent, /nothing to evaluate ahead/);
  overview.dispose();

  // A record whose problems round 1 lists by now (Continue included them) is history: nothing to say, nothing to do.
  data = addedRun((d) => {
    d.plan.resume = { ...d.plan.resume, can_resume: true, parts: [], new_problems: false, added_problems: [], differences: [] };
    d.state.run.added = record('done', { scores: { problems: 2, solved: 2 } });
    d.state.run.rounds[0].batch.push(...ADDED.map((id) => ({ id, statement: 'S', length: 1, source: null })));
  });
  container = await overviewWith(data);
  assert.equal(addedCard(container).hidden, true);
  overview.dispose();

  // More problems were added after a finished evaluation: it is done for its own, and the rest can be started.
  data = addedRun((d) => {
    d.state.run.added = record('done', { scores: { problems: 2, solved: 2 } });
    d.plan.resume.added_problems = [...ADDED, '09_steiner_upper'];
  });
  container = await overviewWith(data);
  card = addedCard(container);
  assert.match(card.textContent, /1 more problem was added since: 09_steiner_upper/);
  assert.deepEqual(labels(card), [START]);
  overview.dispose();
  assert.doesNotMatch(card.textContent, /\$|USD|dollar/i);
});

await run('"Evaluate the added problems now" is offered only when run.py would do it', async () => {
  const offered = async (name, change, expected) => {
    const container = await overviewWith(addedRun(change));
    const card = addedCard(container);
    assert.equal(labels(card).includes(START), expected, name);
    if (!expected) assert.ok(!labels(container).includes(START), name);
    overview.dispose();
  };
  await offered('everything holds', null, true);
  await offered('round 2 exists', (d) => { d.state.run.rounds[1].harness = 'harness2'; }, false);
  await offered('a sample per round', (d) => { d.plan.config.benchmark.batch_size = 2; }, false);
  await offered('something else changed', (d) => { d.plan.resume.parts = ['config', 'benchmark']; }, false);
  await offered('nothing was added', (d) => { d.plan.resume.added_problems = []; }, false);
  await offered('round 1 has no frozen harness', (d) => { d.state.run.rounds[0].frozen = false; }, false);
  await offered('round 1 has no harness', (d) => { d.state.run.rounds[0].harness = null; }, false);
  await offered('its files are gone', (d) => { d.state.run.rounds[0].missing = true; }, false);
  await offered('the plan is not available', (d) => { d.plan.ok = false; }, false);
  await offered('no run', (d) => { d.plan.resume.run_exists = false; d.state.run = { exists: false, rounds: [], current: { round: null, stage: 'idle' } }; }, false);
  await offered('it runs', (d) => { d.state.external_added = [outsideProcess]; d.state.run.added = record('running'); }, false);
  await offered('the runner code changed too (run.py allows it)', (d) => { d.plan.resume.parts = ['benchmark', 'source']; }, true);
  await offered('the search runs (it goes on in parallel)', (d) => { d.state.live = true; }, true);
});

await run('Evaluate the added problems now: the dialog says what it is, what it calls and what it costs, then starts the job', async () => {
  const data = addedRun((d) => { d.state.live = true; realModels(d); });
  const container = await overviewWith(data);
  press(addedCard(container), START);
  const box = await dialog('Evaluate the added problems now?');
  const words = box.textContent;
  assert.match(words, /This makes paid model calls, in parallel with the running search; the weekly-limit share shown on the Overview grows faster\./);
  assert.match(words, /The base model and the judge go through Codex CLI to OpenAI/);
  assert.match(words, /Round 1's harness \(harness1, the seed\) is run on 2 problems that the run does not list yet: 07_Naskrecki and 08_crossing_families\./);
  assert.match(words, /First base model: gpt-6\.1-sol, effort max/);
  assert.match(words, /Second base model: claude-opus-5-5, effort max/);
  assert.match(words, /Judge: .+, effort /);
  assert.match(words, /A failure of one problem never stops the others that are running: they finish and are kept\./);
  assert.match(words, /Start it again to redo only what failed or is missing/);
  assert.match(words, /While it runs, Continue is not available/);
  assert.doesNotMatch(words, /\$|USD|dollar/i);
  assert.doesNotMatch(words, /runner code differs/);
  press(box, 'Evaluate them now');
  await tick(); await tick();
  assert.deepEqual(posted.map((p) => [p.path, p.body]), [['/api/job/start', { kind: 'add_problems', config: data.context.path }]]);
  overview.dispose();
});

await run('Evaluate the added problems now while the run is paused, with the runner code changed: said so, and refused when it started meanwhile', async () => {
  const data = addedRun((d) => { d.plan.resume.parts = ['benchmark', 'source']; realModels(d); });
  let container = await overviewWith(data);
  press(addedCard(container), START);
  const box = await dialog('Evaluate the added problems now?');
  assert.match(box.textContent, /This makes paid model calls \(no search is running now, so it works alone\); the weekly-limit share shown on the Overview grows while it runs\./);
  assert.match(box.textContent, /The runner code differs from the version this run started with\./);
  press(box, 'Cancel');
  await tick(); await tick();
  assert.deepEqual(posted, []);
  overview.dispose();
  // Someone started it between the page being drawn and the button being pressed: run.py's state is read again.
  container = await overviewWith(addedRun());
  answers['/api/state'] = { ...clone(data.state), run: { ...clone(data.state.run), added: record('running') }, external_added: [outsideProcess] };
  press(addedCard(container), START);
  const refusal = await dialog('Cannot evaluate the added problems yet');
  assert.match(refusal.textContent, /already being evaluated by a separate process/);
  press(refusal, 'Close');
  await tick(); await tick();
  assert.deepEqual(posted, []);
  overview.dispose();
});

await run('Evaluate the added problems now with stand-in models says nothing leaves the computer', async () => {
  const data = addedRun();
  const container = await overviewWith(data);
  press(addedCard(container), START);
  const box = await dialog('Evaluate the added problems now?');
  assert.match(box.textContent, /Offline\. Every model it calls is a local stand-in\. Nothing is sent to a provider and no usage limit is used\./);
  assert.doesNotMatch(box.textContent, /paid model calls/);
  press(box, 'Cancel');
  await tick(); await tick();
  overview.dispose();
});

await run('Pause on the card pauses the process of added problems only: an outside one through its pid, ours through its job', async () => {
  let data = addedRun((d) => { d.state.run.added = record('running'); d.state.external_added = [outsideProcess]; });
  answers['/api/external/stop'] = { ok: true };
  answers['/api/job/stop'] = { id: 'j9', status: 'stopping' };
  let container = await overviewWith(data);
  press(addedCard(container), 'Pause (stop and save)');
  let box = await dialog('Pause the evaluation of the added problems (stop and save)?');
  assert.match(box.textContent, /started outside the UI: PID 43273/);
  assert.match(box.textContent, /The search of the run is not touched\./);
  assert.match(box.textContent, /The UI never freezes or kills it by itself; if saving takes unusually long, the page says so and offers Force stop\./);
  press(box, 'Pause (stop and save)');
  await tick(); await tick();
  assert.deepEqual(posted.map((p) => [p.path, p.body]), [['/api/external/stop', { pid: 43273, started: outsideProcess.started, config: data.context.path }]]);
  overview.dispose();
  posted.length = 0;
  data = addedRun((d) => { d.state.run.added = record('running'); d.state.added_job = { id: 'j9', kind: 'add_problems', status: 'running', pid: 777, command_line: 'python -B run.py add-problems --config w.yaml' }; });
  answers['/api/external/stop'] = { ok: true };
  answers['/api/job/stop'] = { id: 'j9', status: 'stopping' };
  container = await overviewWith(data);
  press(addedCard(container), 'Pause (stop and save)');
  box = await dialog('Pause the evaluation of the added problems (stop and save)?');
  assert.match(box.textContent, /started from this UI: PID 777/);
  press(box, 'Pause (stop and save)');
  await tick(); await tick();
  assert.deepEqual(posted.map((p) => [p.path, p.body]), [['/api/job/stop', { id: 'j9' }]]);
  overview.dispose();
});

await run('The added problems card says Pausing while the evaluation saves, and offers Force stop (which asks first) only once the usual time is over', async () => {
  const asked = { ...outsideProcess, interrupted_at: 1791061361, pausing_until: 1791061511 };
  const stateAt = (now) => addedRun((d) => { d.state.run.added = record('running'); d.state.external_added = [asked]; d.state.now = now; });
  // Within the usual time: Pausing, nothing to press.
  let data = stateAt(1791061400);
  answers['/api/external/force-stop'] = { ok: true };
  posted.length = 0;
  let container = await overviewWith(data);
  let card = addedCard(container);
  assert.match(card.textContent, /Pausing since .*it is saving everything and exits by itself/);
  assert.ok(labels(card).includes('Pausing…'), labels(card).join('|'));
  assert.ok(!labels(card).some((label) => /Force stop/.test(label)), 'no Force stop yet');
  overview.dispose();
  // Past it: still pausing; Force stop asks, and Keep waiting leaves it alone.
  data = stateAt(1791061700);
  answers['/api/external/force-stop'] = { ok: true };
  container = await overviewWith(data);
  card = addedCard(container);
  assert.match(card.textContent, /Still pausing since .*The UI does nothing on its own; wait for it, or force-stop it and lose whatever it has not saved\./);
  press(card, 'Force stop (unsaved work is lost)');
  let box = await dialog('Force stop the evaluation of the added problems?');
  assert.match(box.textContent, /Force stop ends run\.py add-problems and every model process it started at once, with no chance to save\./);
  press(box, 'Keep waiting');
  await tick(); await tick();
  assert.deepEqual(posted, [], 'Keep waiting sends nothing');
  press(addedCard(container), 'Force stop (unsaved work is lost)');
  box = await dialog('Force stop the evaluation of the added problems?');
  press(box, 'Force stop (unsaved work is lost)');
  await tick(); await tick();
  assert.deepEqual(posted.map((p) => [p.path, p.body]), [['/api/external/force-stop', { pid: 43273, started: outsideProcess.started, config: data.context.path }]]);
  overview.dispose();
});

await run('The Problems page marks the added problems, says Continue includes them, and offers to evaluate them', async () => {
  const data = addedRun();
  const fixture = load('problems.json');
  const listing = clone(fixture.problems);
  const extra = clone(listing.problems[0]);
  Object.assign(extra, { id: ADDED[0], file: ADDED[0] + '.md', answers: [], answer_file: null });
  listing.problems.push(extra);
  listing.run.changes = [`problem ${ADDED[0]}.md was added`, `problem ${ADDED[1]}.md was added`];
  answers['/api/problems'] = listing;
  answers['/api/problem'] = fixture.problem;
  store.store.run = data.state;
  store.store.plan = data.plan;
  const container = document.createElement('div');
  await problems.render(container, {});
  await tick();
  const words = container.textContent;
  assert.match(words, /2 problems were added since that run started: 07_Naskrecki, 08_crossing_families\./);
  assert.match(words, /Continue includes them after a confirmation: round 1 then also evaluates them, reusing every evaluation that exists/);
  assert.doesNotMatch(words, /so Continue is refused/);
  assert.ok(labels(container).includes(START));
  const marks = container.querySelectorAll('span').filter((e) => e.textContent === 'added');
  assert.equal(marks.length, 1);  // Only the row the listing holds; the other problem is not in this folder listing.
  // Something else changed too: the note says Continue is still refused.
  data.plan.resume.new_problems = false;
  data.plan.resume.parts = ['config', 'benchmark'];
  store.store.plan = data.plan;
  problems.update('plan');
  assert.match(container.textContent, /but Continue is refused as things stand: something else changed too/);
  assert.ok(!labels(container).includes(START));
  // After round 2 started, they cannot join the run any more.
  data.plan.resume.new_problems = true;
  data.plan.resume.parts = ['benchmark'];
  store.store.run = { ...data.state, run: { ...data.state.run, rounds: data.state.run.rounds.map((entry, index) => (index === 1 ? { ...entry, harness: 'harness2' } : entry)) } };
  store.store.plan = data.plan;
  problems.update('plan');
  assert.match(container.textContent, /Problems were added after round 2 started, so Continue is refused/);
  assert.ok(!labels(container).includes(START));
  // A change that is no addition keeps the old words.
  data.plan.resume = { ...data.plan.resume, added_problems: [], new_problems: false };
  store.store.plan = data.plan;
  listing.run.changes = ['problem 01_det_par_reach.tex was changed'];
  problems.update('plan');
  assert.match(container.textContent, /Problems changed since that run started, so Continue is refused/);
  problems.dispose();
});

await run('The Scoreboard, the Harnesses page and the ledger mark what was evaluated outside its round', async () => {
  const evaluation = (problem, extra) => ({ problem, comparison: 'harness1', role: 'challenger', dir: `/m/harness1/problem_${problem}/evaluation_harness1_challenger`,
    scored: true, counted: true, score: 1, category: 'PASS', seconds: 30, tokens: { weighted: 1200, total: 2000 }, models: {}, memory_peak_mb: 100, ...extra });
  const rows = [evaluation('p1'), evaluation('p9', { outside_round: true })];
  const stats = { evaluations: 2, problems: 2, solved: 2, pass: 2, pass_with_fix: 0, reject: 0, failures: 0, seconds: 60, seconds_solved: 60, calls: 2,
    tokens_total: 4000, tokens_weighted: 2400, tokens_total_solved: 4000, tokens_weighted_solved: 2400, memory_peak_mb: 100, memory_peak_mb_max: 100, memory_peak_mb_solved: 100 };
  const harness = { name: 'harness1', number: 1, dir: '/m/harness1', run_id: 'r1', iteration: 1, origin: 'seeded', seed: '/seeds/tcs', has_source: true, files: ['harness.py'],
    status: null, result: null, decision: null, faced: null, proposals: 0, evaluations: rows, stats, created: 1 };
  setup('paused.json');
  answers['/api/harnesses'] = { memory_dir: '/m', harnesses: [harness], runs: { r1: { name: 'run', dir: '/r' } }, current_run: 'r1', best: null };
  answers['/api/problems'] = { problems: [] };
  const board = await import(UI + 'views/scoreboard.js');
  let container = document.createElement('div');
  await board.render(container);
  await tick(); await tick();
  const marked = container.querySelectorAll('span').filter((e) => e.textContent === 'added');
  assert.equal(marked.length, 1);
  assert.match(container.textContent, /p9: Added to the problem folder after the run started: evaluated outside the round/);
  assert.ok(find(container, (e) => e.tagName === 'BUTTON' && /p9: PASS|harness1 on p9/.test(e.attributes['aria-label'] || '') && /added, evaluated outside the round/.test(e.attributes['aria-label'])));
  board.dispose();
  // The Harnesses page: the evaluations table marks the problem too.
  answers['/api/harness'] = { name: 'harness1', dir: '/m/harness1', origin: { run_id: 'r1', iteration: 1 }, kind: 'seeded', seed: '/seeds/tcs', seed_files: [], result: null, decision: null,
    faced: null, batch: ['p1'], files: [{ name: 'harness.py', size: 10, path: '/m/harness1/src/harness.py', text: 'def solve(problem, llm):\n    return llm(problem)\n', truncated: false }],
    integrity: null, rationale: '', proposals: [], evaluations: rows, stats, memory_index: null };
  const harnesses = await import(UI + 'views/harnesses.js');
  container = document.createElement('div');
  await harnesses.render(container, { name: 'harness1', tab: 'evaluations' });
  await tick(); await tick(); await tick();
  assert.equal(container.querySelectorAll('span').filter((e) => e.textContent === 'added').length, 1);
  assert.match(container.textContent, /A problem marked added was added to the problem folder after the run started and evaluated outside the round/);
  harnesses.dispose();
  // The ledger: the problem column says so.
  const listing = clone(load('paused.json').ledger);
  const student = listing.calls.find((call) => call.kind === 'student');
  Object.assign(student, { problem: 'p9', outside_round: true });
  answers['/api/ledger'] = listing;
  container = document.createElement('div');
  await ledgerView.render(container, {});
  await tick(); await tick();
  assert.match(container.textContent, /added, outside the round/);
  ledgerView.dispose();
});

await run('Settings > Validate says that added problems can join the existing run', async () => {
  const data = addedRun((d) => { d.plan.runner = '/usr/bin/python'; });
  store.store.boot = load('boot.json');
  store.store.run = data.state;
  answers['/api/config/validate'] = { plan: data.plan, errors: {} };
  const settingsView = await import(UI + 'views/settings.js');
  let container = document.createElement('div');
  await settingsView.render(container, {});
  press(container, 'Validate');
  await tick(); await tick();
  const words = container.textContent;
  assert.match(words, /Problems were added since the existing run started\./);
  assert.match(words, /Changed since it started: problem set\./);
  assert.match(words, /Continue on the Overview asks you to include the added problems: round 1 \(the seed harness\) then also evaluates them, reusing every evaluation that exists\./);
  assert.doesNotMatch(words, /cannot be continued with these settings/);
  settingsView.dispose();
  // With the runner code changed too, it says that as well; with another change it keeps the old words.
  data.plan.resume.parts = ['benchmark', 'source'];
  container = document.createElement('div');
  await settingsView.render(container, {});
  press(container, 'Validate');
  await tick(); await tick();
  assert.match(container.textContent, /\(and to accept the new runner code, which changed too\)/);
  settingsView.dispose();
  Object.assign(data.plan.resume, { parts: ['config', 'benchmark'], new_problems: false });
  container = document.createElement('div');
  await settingsView.render(container, {});
  press(container, 'Validate');
  await tick(); await tick();
  assert.match(container.textContent, /The existing run in this run folder cannot be continued with these settings\./);
  settingsView.dispose();
});

await run('The Guide and the Settings page tell how added problems join a run', async () => {
  const guide = await import(UI + 'views/guide.js');
  const container = document.createElement('div');
  await guide.render(container);
  assert.match(container.textContent, /Problems added to the problem folder after the run started can join it while round 2 has not started/);
  assert.match(container.textContent, /--accept-new-problems/);
  assert.match(container.textContent, /run\.py add-problems/);
  assert.match(container.textContent, /added_problems\.json/);
  assert.match(store.BETWEEN_ROUNDS, /problems added before round 2 starts are the exception/);
});

// ------------------------------------------------------------------ the role is "base model", never "student"
// The records, the API and these fixtures still call the first role "student" (kind: 'student', the fields student and
// students). A person must never read that word: each page and dialog drawn below is read back as text, hover tips and
// aria labels, and none of it may say "student". Every drawing also has to show "base model" where the role is named,
// so that a page that came out empty cannot pass.
const SHOWN_ATTRIBUTES = ['aria-label', 'aria-description', 'title', 'placeholder', 'alt'];

// Everything of `root` a person can read: its text, its hover tips and its aria labels.
function readable(root) {
  const found = [];
  const walk = (node) => {
    if (node.tagName === undefined) { found.push(node.data); return; }
    for (const name of SHOWN_ATTRIBUTES) if (node.attributes[name]) found.push(node.attributes[name]);
    if (node.dataset.tip) found.push(node.dataset.tip);
    node.childNodes.forEach(walk);
  };
  walk(root);
  return found;
}
// Where it still says "student" or "students", with a few words around each.
const roleWordIn = (root) => readable(root).flatMap((piece) => [...String(piece).matchAll(/[\s\S]{0,36}\bstudents?\b[\s\S]{0,36}/gi)].map((found) => found[0]));
const noRoleWord = (root, where) => assert.deepEqual(roleWordIn(root), [], `${where} still says "student"`);
const tabsOf = (box) => buttonsOf(box).filter((b) => b.attributes.role === 'tab');

await run('The Overview of a paused or finished run, with stand-in or real models, says "base model", never "student"', async () => {
  for (const [name, fixture, change] of [['stand-in models', 'paused.json', null], ['real models', 'paused.json', realModels], ['a finished run', 'finished.json', null]]) {
    const container = await overviewWith(setup(fixture, change));
    await tick(); await tick();
    assert.ok(find(container, (e) => e.tagName === 'DT' && e.textContent === 'Base models'), 'the Goal card names the base models: ' + name);
    assert.match(container.textContent, /\d+ base model calls|unlimited base model calls/, name);
    assert.ok(find(container, (e) => e.tagName === 'TEXT' && e.textContent === 'Base models solve'), 'the diagram names them: ' + name);
    noRoleWord(container, `the Overview of ${name}`);
    overview.dispose();
  }
});

await run('The Overview of a run in flight (its tokens, waiting calls, running and interrupted evaluations) says "base model", never "student"', async () => {
  const data = setup('paused.json');
  const state = clone(data.state);
  const entry = state.run.rounds[0];
  Object.assign(entry, { state: 'evaluating', result: null, decision: null, scored: 0 });
  // One evaluation is interrupted after 3 calls, one before its first call; the others are solving, 4 calls in.
  entry.cells.challenger = entry.cells.challenger.map((cell, index) => ({ ...cell, state: 'solving', score: null, category: null, tokens: null, seconds: null, activity: '',
    calls: [4, 3, 0][index] ?? 4, interrupted: index === 1 || index === 2 }));
  state.run.current = { round: 1, stage: 'evaluate' };
  const now = live.usage.now;
  const waiting = { reason: 'provider_unavailable', since: now - 600, next_check: now + 300, retry_now: false, can_retry_now: true,
    calls: [{ role: 'student', problem: '01_det_par_reach', attempts: 2, since: now - 600, last_error: 'the provider is unavailable' }, { role: 'judge', since: now - 60 }] };
  answers['/api/usage'] = { ...clone(live.usage), waiting };
  answers['/api/memory'] = live.episode;
  answers['/api/jobs'] = { jobs: [] };
  store.store.run = { ...state, live: true };
  store.store.plan = data.plan;
  store.store.boot = load('boot.json');
  const container = document.createElement('div');
  await overview.render(container);
  await tick(); await tick(); await tick();
  const words = container.textContent;
  assert.match(words, /Solving 01_det_par_reach for the challenger, 4 base model calls so far/);
  assert.match(words, /stopped after 3 base model calls/);
  assert.match(words, /stopped before a base model call/);
  assert.match(words, /by kind of token, by role and by base model/);
  assert.match(words, /Base models/);  // The tile of the role, and the table row.
  assert.match(words, /By base model/);
  assert.match(words, /Base model 1: gpt-6\.1-sol/);
  assert.match(words, /base model · solver-001\/call-00\d/);  // The calls in flight: the role value 'student' is not shown.
  // Only a short retry window is left: the note promises no waiting for the usage limit, and says what happens after it.
  assert.match(words, /Retrying: 2 calls failed for a reason that may pass and are tried again\./);
  assert.match(words, /If the failure lasts about 15 minutes, or when the usage limit is reached, the whole run pauses with everything saved and Continue resumes it\./);
  assert.doesNotMatch(words, /wait because the usage limit|until the limit is reset/);
  assert.match(words, /base model call on 01_det_par_reach: 2 attempts, waiting for 10m/);
  assert.match(words, /judge call: waiting for 1m/);
  assert.ok(buttonsOf(container).some((b) => b.textContent === 'Retry now'), 'Retry now is offered while the runner offers it');
  noRoleWord(container, 'the Overview of a run in flight');
  overview.dispose();
  // A runner that offers no retry-now file gets no button.
  answers['/api/usage'] = { ...clone(live.usage), waiting: { ...waiting, can_retry_now: false } };
  const again = document.createElement('div');
  await overview.render(again);
  await tick(); await tick(); await tick();
  assert.match(again.textContent, /Retrying: 2 calls failed/);
  assert.ok(!buttonsOf(again).some((b) => b.textContent === 'Retry now'));
  overview.dispose();
});

await run('The Start and Continue dialogs, with stand-in or real models, say "base model", never "student"', async () => {
  const fresh = (d) => { d.plan.resume = { run_exists: false, run_dir_empty: true }; d.state.run = { exists: false, rounds: [], current: { round: null, stage: 'idle' } }; };
  for (const [name, change] of [['stand-in models', null], ['real models', realModels]]) {
    for (const resume of [true, false]) {
      setup('paused.json', (d) => { if (!resume) fresh(d); if (change) change(d); });
      const done = store.startSearch(resume);
      const box = await dialog(resume ? 'Continue the run?' : 'Start the search?');
      const words = box.textContent;
      assert.match(words, /on the base models \(gpt-6\.1-sol, effort max and claude-opus-5-5, effort max\) through /, name);
      assert.match(words, /A harness may (make at most \d+|make any number of) base model calls per problem/, name);
      assert.match(words, /A base model call that fails for a reason that may pass is tried again for up to 15 minutes; after that, or when the usage limit is reached, the whole run pauses with everything saved and Continue resumes it/, name);
      assert.doesNotMatch(words, /up to 6 times|every 5 minutes|until the limit is reset/, name);
      assert.match(words, /Timeouts: proposer .*base model call .*whole problem .* of active time, tokens per problem no limit\./, name);
      if (name === 'real models') assert.match(words, /[Tt]he base model and the judge go through Codex CLI to OpenAI/, name);
      noRoleWord(box, `the ${resume ? 'Continue' : 'Start'} dialog with ${name}`);
      press(box, 'Cancel');
      await done;
    }
  }
  // A change that blocks Continue: the dialog says what may change between rounds, and what may not.
  setup('paused.json', (d) => { Object.assign(d.plan.resume, { can_resume: false, runner_only: false, parts: ['config'], differences: ['settings: target.effort: max -> high'] }); });
  const done = store.startSearch(true);
  const box = await dialog('Cannot continue yet');
  assert.match(box.textContent, /the base models' token weights/);
  assert.match(box.textContent, /the judge \(its settings or judge\/ files\), the base models, the limits/);
  noRoleWord(box, 'the dialog that refuses Continue');
  press(box, 'Close');
  await done;
  assert.doesNotMatch(store.BETWEEN_ROUNDS, /\bstudents?\b/i);
});

await run('Settings (the second base model on and off, Validate, the YAML and commands tab) says "base model", never "student"', async () => {
  const settingsView = await import(UI + 'views/settings.js');
  for (const second of [true, false]) {
    const data = setup('paused.json', (d) => { if (!second) d.context.form.target2.model = ''; });
    store.store.boot = load('boot.json');
    store.store.run = data.state;
    answers['/api/config/validate'] = { plan: { ...data.plan, runner: '/usr/bin/python' }, errors: {} };
    answers['/api/config/preview'] = { yaml: 'target:\n  model: gpt-6.1-sol\n', errors: {} };
    const name = `the second base model ${second ? 'on' : 'off'}`;
    let container = document.createElement('div');
    await settingsView.render(container, { tab: 'workflow' });
    const switchBox = find(container, (e) => e.attributes['aria-label'] === 'Second base model on');
    assert.ok(switchBox, 'its switch: ' + name);
    assert.equal('checked' in switchBox.attributes, second);
    assert.match(container.textContent, second ? /A harness reaches this base model with .*plain llm\(prompt\) goes to the default base model\./ : /Harnesses have only the default base model\./, name);
    assert.ok(readable(container).some((piece) => /^Off: harnesses have only the default base model\./.test(piece)), 'the switch tip: ' + name);
    noRoleWord(container, `the Settings form with ${name}`);
    press(container, 'Validate');
    await tick(); await tick();
    assert.ok(find(container, (e) => e.tagName === 'H3' && e.textContent === 'Base models'), 'Validate lists the base models: ' + name);
    noRoleWord(container, `the Settings form, validated, with ${name}`);
    assert.ok(readable(container).some((piece) => /field checks, the problem set, the base models, the seed harness/.test(piece)), 'the Validate tip: ' + name);
    settingsView.dispose();
    container = document.createElement('div');
    await settingsView.render(container, { tab: 'yaml' });
    await tick(); await tick();
    assert.match(container.textContent, /Validate only: problem count, base models, sandbox and round 1\. No model calls\./);
    assert.ok(readable(container).some((piece) => /proposer, the two base models, limits and the judge\./.test(piece)), 'the tab tips');
    noRoleWord(container, `the YAML and commands tab with ${name}`);
    settingsView.dispose();
  }
  // One base model only: the heading is singular.
  const data = setup('paused.json');
  store.store.boot = load('boot.json');
  store.store.run = data.state;
  answers['/api/config/validate'] = { plan: { ...data.plan, runner: '/usr/bin/python', students: data.plan.students.slice(0, 1) }, errors: {} };
  const container = document.createElement('div');
  await settingsView.render(container, { tab: 'workflow' });
  press(container, 'Validate');
  await tick(); await tick();
  assert.ok(find(container, (e) => e.tagName === 'H3' && e.textContent === 'Base model'));
  noRoleWord(container, 'the validation of one base model');
  settingsView.dispose();
});

await run('The ledger says "base model" for the role of a call: its table, filters, charts and weights, in every state of a call', async () => {
  const data = setup('paused.json');
  const listing = clone(data.ledger);
  const calls = listing.calls.filter((call) => call.kind === 'student');
  Object.assign(calls[0], { status: 'retried', error: 'Codex did not complete successfully' });
  Object.assign(calls[1], { status: 'error', refused: "The 'gpt-6.1-sol' model is not supported when using Codex with a ChatGPT account.", error: 'x (the provider refused the request: ...)' });
  Object.assign(calls[2], { status: 'running', usage: null, tokens: null, live: live.usage.in_flight[0].live });
  answers['/api/ledger'] = listing;
  store.store.run = data.state;
  const container = document.createElement('div');
  await ledgerView.render(container, {});
  await tick(); await tick();
  const words = container.textContent;
  assert.match(words, /Base models of this run: first base model gpt-6\.1-sol, second base model claude-opus-5-5\./);
  assert.match(words, /Base model/);
  assert.ok(find(container, (e) => e.tagName === 'OPTION' && e.textContent === 'Base model'), 'the Role filter offers the base model');
  assert.ok(readable(container).some((piece) => /^Proposer, base model, judge or researcher\. Click to sort\.$/.test(piece)), 'the Role column tip');
  assert.ok(readable(container).some((piece) => /^Proposer, base model, judge or researcher calls\.$/.test(piece)), 'the Role filter tip');
  assert.ok(readable(container).some((piece) => /The workflow's base models are named first and second base model\./.test(piece)), 'the Model filter tip');
  assert.ok(readable(container).some((piece) => /from the base models' token weights/.test(piece)), 'the weighted tokens tip');
  assert.match(words, /Proposer and judge calls are weighted like the base model that runs the same model; a model no base model runs now keeps/);
  noRoleWord(container, 'the ledger');
  ledgerView.dispose();
});

// The value shown next to a label of a key/value list (dt and dd), or null.
const fact = (node, label) => {
  const term = find(node, (e) => e.tagName === 'DT' && e.textContent === label);
  return term ? term.parentNode.children[term.parentNode.children.indexOf(term) + 1].textContent : null;
};
// Every tab of a drawer in turn, each one checked for the old word (and handed to `inspect`); what all of them said, joined.
async function everyTab(box, where, inspect = () => {}) {
  const names = tabsOf(box).map((b) => b.textContent);
  assert.ok(names.length >= 6, `${where} has its tabs: ${names}`);
  let seen = '';
  for (let index = 0; index < names.length; index += 1) {
    tabsOf(box)[index].click();
    await tick();
    noRoleWord(box, `${where}, the ${names[index]} tab`);
    inspect(names[index]);
    seen += ' ' + box.textContent;
  }
  return seen;
}

// A base model call of the ledger, as the tests below open it.
const baseCall = (extra) => ({ id: 'm:harness1/problem_p1/evaluation_harness1_challenger/solver-001/call-001', kind: 'student', student: 1, status: 'ok', backend: 'codex',
  model: 'gpt-6.1-sol', effort: 'high', path: '/x/call-001', sub: 'solver-001/call-001', harness: 'harness1', role: 'challenger', problem: 'p1', iteration: 1,
  provider: 'OpenAI', via: 'Codex CLI', usage: { input: 1000, cached: 500, cache_write: 0, output: 100, reasoning: 40, fresh: 500, total: 1100 },
  tokens: usage.breakdown({ input: 1000, cached: 500, cache_write: 0, output: 100, reasoning: 40 }, usage.FALLBACK_WEIGHTS),
  weights: usage.FALLBACK_WEIGHTS, weights_source: 'workflow', seconds: 12, tools: true, web: 'live', ...extra });
// What /api/call answers for it: the three explanations the ledger keeps for every call of the kind are in `about`.
const ABOUT = [
  'The prompt below is the exact text piped to the CLI. The CLI wraps it with its own system prompt, tool definitions and environment context before sending; those are not written to disk and are not shown, but they are included in the token counts.',
  'This call had tools. Everything a tool returned (file contents, command output) was sent back to the provider as part of the conversation: see the entries marked \'returned to the model\' in the Timeline.',
  'Hosted web search was enabled: search queries were issued through the provider. The Codex CLI records each query; what a search returned is in the event stream only with newer Codex versions.',
];
const callAnswer = (record, extra) => ({ ...callDetail(record), settings: { role: 'student', model: 'gpt-6.1-sol', effort: 'xhigh', tools: ['shell'] }, about: ABOUT,
  episode: { folder: '/x', status: 'ok', calls: 3, seconds: 12, configured_effort: 'max', sandbox: 'codex', tokens: { weighted: 1234, total: 5000 }, warnings: [],
    limits: { max_calls: 0, problem_timeout_seconds: 43200, max_parallel_calls: 2 } },
  warnings: { errors: [] }, files: [{ name: 'prompt.txt', size: 9, path: '/x/prompt.txt' }], ...extra });
const openedCall = async (record, extra) => {
  answers['/api/call'] = callAnswer(record, extra);
  answers['/api/call/timeline'] = { entries: [], total: 0 };
  callView.openCall(record.id);
  await tick(); await tick();
  return dialogs()[dialogs().length - 1];
};

await run('The call dialog says "base model", never "student", on every tab and with every source of the token weights', async () => {
  setup('paused.json');
  assert.equal(drawers.openCall, callView.openCall, 'the Overview, the Harnesses page and the ledger open the same dialog');
  // Where the weights come from, under Tokens.
  const weights = {
    workflow: /token weights of the workflow's base model on gpt-6\.1-sol as the workflow file sets them now/,
    call: /No base model of the workflow runs this model now, so the token weights recorded with the call \(request\.json\) apply\./,
    run: /No base model of the workflow runs this model now, so the token weights the run started with \(run\.json\) apply\./,
    default: /No base model of the workflow runs gpt-6\.1-sol, so run\.py's default weights for codex models apply\./,
  };
  for (const [source, number] of [['workflow', 1], ['call', 2], ['run', 1], ['default', 2]]) {
    const box = await openedCall(baseCall({ weights_source: source, student: number }));
    assert.equal(find(box, (e) => e.tagName === 'H2').textContent, 'Base model call');
    const where = `the call dialog with ${source} weights`;
    let inspected = 0;
    const seen = await everyTab(box, where, (tab) => {
      if (tab !== 'Settings') return;
      inspected += 1;
      assert.equal(fact(box, 'Role'), 'Base model', where);
      assert.equal(fact(box, 'Base model'), number === 1 ? 'first base model' : 'second base model', where);
      assert.match(fact(box, 'Effort'), /\(chosen for this call by the harness; the base model's setting is max\)/, where);
      assert.equal(fact(box, 'Calls'), '3', where);
      assert.equal(fact(box, 'Limits'), 'no call limit in the workflow (a harness can have limits of its own), 12h 00m per problem, 2 at a time', where);
    });
    assert.equal(inspected, 1, where + ': its settings tab was looked at');
    assert.match(seen, weights[source], where);
    box.close();
  }
});

await run('The call dialog opens on the prompt and the response, one above the other, exactly as recorded; the explanations are not in the way', async () => {
  setup('paused.json');
  const prompt = 'Solve the following problem.\n\nPROBLEM:\n$a_{i}$ * b * c  # not a heading\n   indented\ttab\n';
  const response = '  **Proof.**  Let $G$ be a tournament.\n\n\tQED  \n\n\n';
  const box = await openedCall(baseCall({}), { prompt, response, reasoning: 'Thinking about the potential.', prompt_sha256: 'abc123' });
  // The header: the call's id, how it ended, the model, the time and the tokens, where it belongs.
  assert.match(box.textContent, /m:harness1\/problem_p1\/evaluation_harness1_challenger\/solver-001\/call-001/);
  assert.match(box.textContent, /Completed/);
  assert.match(box.textContent, /gpt-6\.1-sol · high/);
  assert.match(box.textContent, /1,000 in \(500 from cache\) · 100 out, 40 of it reasoning/);
  assert.match(box.textContent, /round 1 · harness1 · challenger · p1 · call 1/);
  // The tabs: the exchange first, then the others.
  assert.deepEqual(tabsOf(box).map((b) => b.textContent.replace(/\d+$/, '')), ['Prompt and response', 'Timeline', 'Tokens', 'Sandbox', 'Settings', 'Warnings', 'Files']);
  assert.equal(tabsOf(box)[0].attributes['aria-selected'], 'true');
  // Two blocks, in this order, both in view at once.
  const blocks = box.querySelectorAll('section');
  assert.deepEqual(blocks.map((b) => find(b, (e) => e.tagName === 'H3').textContent), ['Sent to the base model', 'Returned by the Codex CLI']);
  const [sent, received] = blocks;
  assert.match(sent.textContent, /The exact text piped to the Codex CLI/);
  assert.match(received.textContent, /The final message of the CLI, exactly as returned/);
  // Verbatim: a preformatted box whose text is the recorded text, byte for byte (nothing trimmed, rendered or highlighted).
  const textOf = (block) => find(block, (e) => e.tagName === 'PRE' && /\bcode\b/.test(e.attributes.class || '')).textContent;
  assert.equal(textOf(sent), prompt);
  assert.equal(textOf(received), response);
  assert.equal(find(received, (e) => e.tagName === 'PRE' && /\bcode\b/.test(e.attributes.class || '')).children.length, 0, 'no highlighting');
  assert.ok(buttonsOf(received).some((b) => b.textContent === 'Copy') && buttonsOf(received).some((b) => b.textContent === 'Download'), 'Copy and Download');
  assert.ok(buttonsOf(received).some((b) => b.textContent === 'Rendered'), 'the source can be rendered on request');
  // The reasoning summary follows the response, collapsed.
  const reasoning = find(received, (e) => e.tagName === 'DETAILS');
  assert.match(find(reasoning, (e) => e.tagName === 'SUMMARY').textContent, /^Reasoning summary the CLI exposed$/);
  assert.ok(!('open' in reasoning.attributes), 'collapsed');
  assert.ok(sent.contains(find(sent, (e) => e.tagName === 'PRE')) && !received.contains(find(sent, (e) => e.tagName === 'PRE')));
  // The old explanatory boxes are not in this view...
  for (const sentence of ABOUT) assert.ok(!box.textContent.includes(sentence), 'not in the default view: ' + sentence.slice(0, 40));
  assert.ok(!find(box, (e) => e.attributes && /\bnote\b/.test(e.attributes.class || '') && /info/.test(e.attributes.class || '')), 'no blue box');
  // ...they are one collapsed disclosure inside the Settings tab.
  press(box, 'Settings');
  await tick();
  const about = find(box, (e) => e.tagName === 'DETAILS' && /About this record/.test(find(e, (s) => s.tagName === 'SUMMARY').textContent));
  assert.ok(about, 'About this record');
  assert.ok(!('open' in about.attributes), 'collapsed');
  for (const sentence of ABOUT) assert.ok(about.textContent.includes(sentence), 'in the disclosure: ' + sentence.slice(0, 40));
  noRoleWord(box, 'the exchange and the Settings tab');
  box.close();
});

await run('A call that failed, was interrupted or is still running says so in the place of its response, with the recorded error', async () => {
  setup('paused.json');
  const failed = await openedCall(baseCall({ status: 'error', error: 'Codex did not complete successfully' }), { prompt: 'P', response: '',
    error: { type: 'RuntimeError', error: 'Codex did not complete successfully' }, stderr: 'boom', stderr_bytes: 4 });
  const [, answered] = failed.querySelectorAll('section');
  assert.match(answered.textContent, /This call has no final message\. It failed: RuntimeError: Codex did not complete successfully/);
  assert.match(answered.textContent, /Standard error \(4 B\)/);
  assert.match(failed.textContent, /Failed/);
  failed.close();
  const paused = await openedCall(baseCall({ status: 'interrupted', error: 'Interruption' }), { prompt: 'P', response: '', error: { type: 'Interruption', error: 'usage limit reached' } });
  assert.match(paused.querySelectorAll('section')[1].textContent, /This call has no final message\. It was stopped: Interruption: usage limit reached/);
  paused.close();
  const running = await openedCall(baseCall({ status: 'running', usage: null, tokens: null, live: live.usage.in_flight[0].live }), { prompt: 'P', response: '' });
  assert.match(running.querySelectorAll('section')[1].textContent, /The session is still running; its final message is written when it ends\./);
  running.close();
  // A call that failed but left a message shows both, plainly.
  const both = await openedCall(baseCall({ status: 'error', error: 'late failure' }), { prompt: 'P', response: 'partial text', error: { error: 'late failure' } });
  assert.match(both.querySelectorAll('section')[1].textContent, /Recorded error: late failure/);
  assert.equal(find(both.querySelectorAll('section')[1], (e) => e.tagName === 'PRE' && /\bcode\b/.test(e.attributes.class || '')).textContent, 'partial text');
  both.close();
});

await run('The Warnings tab of a call lists the background tasks that were killed or that failed, with the CLI\'s error', async () => {
  setup('paused.json');
  const stalled = 'Agent stalled: no progress for 600s (stream watchdog did not recover)';
  const record = baseCall({ kind: 'proposer', backend: 'claude', model: 'claude-opus-5-5', provider: 'Anthropic', via: 'Claude Code', warnings: 3 });
  const settings = { role: 'proposer', model: 'claude-opus-5-5', effort: 'max', tools: ['Read', 'Bash', 'Agent'] };
  const warningsTab = (box) => tabsOf(box).find((b) => b.textContent.startsWith('Warnings'));
  const box = await openedCall(record, { prompt: 'P', response: 'R', settings, episode: null,
    warnings: { killed_tasks: ['wf1 (Literature sweep)'], failed_tasks: [`a1 (Proof check): ${stalled}`, 'a2 (Counterexample search)'] } });
  assert.equal(find(box, (e) => e.tagName === 'H2').textContent, 'Proposer call');
  assert.equal(warningsTab(box).textContent, 'Warnings3', 'the count of the ledger');
  warningsTab(box).click();
  await tick();
  const words = box.textContent;
  assert.match(words, /Background tasks killed before they finished \(1\)/);
  assert.ok(words.includes('wf1 (Literature sweep)'));
  assert.match(words, /Sub-agents and workflows that failed \(2\)/);
  assert.ok(words.includes(`a1 (Proof check): ${stalled}`), 'the CLI\'s error is shown as recorded');
  assert.ok(words.includes('a2 (Counterexample search)'));
  assert.match(words, /what they had not done is lost/);
  assert.doesNotMatch(words, /warnings\.json lists nothing/);
  box.close();
  // A failed task alone: the tab says so, not that warnings.json is empty.
  const only = await openedCall({ ...record, warnings: 1 }, { prompt: 'P', response: 'R', settings, episode: null, warnings: { failed_tasks: ['a3 (Sweep)'] } });
  warningsTab(only).click();
  await tick();
  assert.match(only.textContent, /Sub-agents and workflows that failed \(1\)/);
  assert.doesNotMatch(only.textContent, /Background tasks killed/);
  assert.doesNotMatch(only.textContent, /warnings\.json lists nothing/);
  only.close();
  // Web searches past the session's budget (a count): one note that says how many, not that warnings.json is empty.
  const searched = await openedCall({ ...record, warnings: 1 }, { prompt: 'P', response: 'R', settings, episode: null, warnings: { web_search_budget_hit: 3 } });
  warningsTab(searched).click();
  await tick();
  assert.match(searched.textContent, /3 web searches were not performed: the session had used up its web search budget/);
  assert.match(searched.textContent, /CLAUDE_CODE_MAX_WEB_SEARCHES_PER_SESSION/);
  assert.doesNotMatch(searched.textContent, /warnings\.json lists nothing/);
  searched.close();
});

await run('A goal session shows its thread, turns, goal status changes, compactions and exact tokens under Goal details, and its events in the Timeline', async () => {
  setup('paused.json');
  const goal = { thread_id: '019d-thread-1', objective: 'Solve the following problem', status: 'complete', compactions: 1, usage_updates: 41, resumed_from: 'solver-001/call-000',
    usage: { input: 340000, cached: 300000, cache_write: 0, output: 21000, reasoning: 15000, fresh: 40000, visible: 6000, total: 361000 },
    turns: [{ number: 1, id: 'turn-a', trigger: 'explicit', line: 2 }, { number: 2, id: 'turn-b', trigger: 'auto', line: 30 }, { number: 3, id: 'turn-c', trigger: 'auto', line: 70 }],
    statuses: [{ status: 'active', line: 3 }, { status: 'blocked', line: 29 }, { status: 'active', line: 31 }, { status: 'complete', line: 90 }],
    recorded: { thread_id: '019d-thread-1', turns: 3, whatever: 'goal.json as the runner wrote it' } };
  const record = baseCall({ goal: true, thread_id: '019d-thread-1' });
  const box = await openedCall(record, { prompt: 'P', response: 'R', goal });
  assert.match(box.textContent, /goal session/);
  assert.match(box.textContent, /Goal thread/);
  assert.match(box.textContent, /019d-thread-1/);
  assert.deepEqual(tabsOf(box).map((b) => b.textContent.replace(/\d+$/, '')), ['Prompt and response', 'Timeline', 'Goal details', 'Tokens', 'Sandbox', 'Settings', 'Warnings', 'Files']);
  press(box, 'Goal details');
  await tick();
  assert.equal(fact(box, 'Thread'), '019d-thread-1');
  assert.equal(fact(box, 'Goal status'), 'complete');
  assert.equal(fact(box, 'Turns'), '3: 1 started by the meta-harness, 2 continued by Codex on its own');
  assert.equal(fact(box, 'Compactions of the context'), '1');
  assert.match(fact(box, 'Exact tokens'), /340,000 in \(300,000 from cache\) · 21,000 out, 15,000 of it reasoning, as of the last of 41 usage updates/);
  assert.equal(fact(box, 'Continues the goal of'), 'solver-001/call-000');
  assert.match(box.textContent, /active → blocked → active → complete/);
  assert.match(box.textContent, /continued by Codex on its own/);
  assert.ok(find(box, (e) => e.tagName === 'DETAILS' && /goal\.json as recorded/.test(e.textContent)), 'goal.json as recorded');
  noRoleWord(box, 'the Goal details tab');
  // The timeline can be narrowed to the goal's own events; whatever kind of event the server sent shows as a plain note.
  answers['/api/call/timeline'] = { total: 4, entries: [
    { line: 2, dir: 'meta', kind: 'turn', title: 'Turn 1 started (started by the meta-harness)', text: 'turn: turn-a', len: 12 },
    { line: 29, dir: 'meta', kind: 'goal', title: 'Goal status: blocked', text: '{}', len: 2 },
    { line: 50, dir: 'meta', kind: 'compaction', title: 'Context compacted', text: '{}', len: 2 },
    { line: 60, dir: 'meta', kind: 'note', title: 'Event: something.new', text: '{"type": "something.new"}', len: 24 }] };
  press(box, 'Timeline');
  await tick(); await tick();
  assert.match(box.textContent, /Event: something\.new/);
  press(box, 'Goal events');
  await tick();
  assert.match(box.textContent, /Turn 1 started/);
  assert.match(box.textContent, /Context compacted/);
  assert.doesNotMatch(box.textContent, /Event: something\.new/);
  box.close();
});

await run('The evaluation drawer says "base model", never "student", on every tab, with and without calls', async () => {
  setup('paused.json');
  const evaluation = (calls) => ({
    dir: '/m/harness1/problem_p1/evaluation_harness1_challenger', evaluation: { harness: 'harness1', problem_id: 'p1', role: 'challenger', comparison: 'harness1' },
    result: { score: 1, category: 'PASS', seconds: 100, calls: 3, usage: { 'gpt-6.1-sol': { calls: 3, backend: 'codex' } } }, verdict: { verdict: 'PASS', edits: 'none', score: 1, bugs: '' },
    problem: 'S', solution: 'P', fixed_proof: '', tokens: { fresh_input: 1, cached_input: 2, cache_write: 0, output: 3, reasoning: 4, total: 10, weighted: 42 }, models: {}, memory_peak_mb: 139,
    solvers: [{ name: 'solver-001', dir: '/s', tokens: null, memory: live.episode, result: { status: 'ok', seconds: 5 }, sandbox: 'codex', started: 1791130000,
      students: [{ model: 'gpt-6.1-sol', backend: 'codex', effort: 'max' }, { model: 'claude-opus-5-5', backend: 'claude', effort: 'max' }],
      limits: { max_calls: 14 }, warnings: [], calls, work: [], log: '', log_bytes: 0 }],
    judges: [], judge_dir: null });
  for (const calls of [[], [{ name: 'call-001', model: 'gpt-6.1-sol', seconds: 3, state: 'ok' }]]) {
    answers['/api/evaluation'] = evaluation(calls);
    drawers.openEvaluation('/m/harness1/problem_p1/evaluation_harness1_challenger');
    await tick(); await tick();
    const box = dialogs()[dialogs().length - 1];
    assert.match(box.textContent, /42 weighted tokens \(10 tokens\) · 1m 40s · peak memory 139 MB · 3 base model calls · \(gpt-6\.1-sol 3\)/);
    const where = `the evaluation drawer with ${calls.length} calls`;
    const seen = await everyTab(box, where);
    assert.match(seen, /Base models.*gpt-6\.1-sol \(codex, effort max\); claude-opus-5-5 \(claude, effort max\)/, where);
    assert.match(seen, calls.length ? /Base model calls \(1\)/ : /Base model calls \(0\).*No base model call was made\./, where);
    assert.match(seen, /the base model CLIs of its calls/, where);
    // The Memory tab was the last one opened: the process that held the memory at the peak is a base model's CLI.
    assert.ok(find(box, (e) => e.tagName === 'TD' && e.textContent === 'base model'), where);
    assert.ok(!find(box, (e) => e.tagName === 'TD' && e.textContent === 'student'), where);
    box.close();
  }
});

// ------------------------------------------------------------------ interruptions, pauses and limits
const INTERRUPTED = { after_round: 1, next_round: 2, iterations: 3, at: '2026-10-05T10:00:00+00:00', reason: 'interrupted',
  interruption: { kind: 'usage_limit', detail: "You've hit your usage limit", at: '2026-10-05T10:00:00+00:00', paused: ['01_det_par_reach', '03_dirmincut'] } };
const interruptedRun = (change) => setup('paused.json', (d) => {
  d.state.run.paused = clone(INTERRUPTED);
  d.plan.resume.paused = clone(INTERRUPTED);
  if (change) change(d);
});

await run('The Overview of an interrupted run says why, that everything is saved, and offers Continue; the dialog says the round resumes', async () => {
  const data = interruptedRun();
  const container = await overviewWith(data);
  await tick(); await tick();
  const words = container.textContent;
  assert.match(words, /Interrupted in round 2 of 3/);
  assert.match(words, /Interrupted: the usage limit was reached: You've hit your usage limit\. Everything is saved, including each goal's thread\. Resume continues from here: round 2\./);
  assert.match(words, /2 problems were saved mid-way \(01_det_par_reach, 03_dirmincut\)/);
  assert.match(words, /Press Continue when you are ready \(after a usage limit, once it is reset\)/);
  assert.doesNotMatch(words, /the proposer writes a new harness|Paused after round/);
  assert.ok(buttonsOf(container).some((b) => b.textContent === 'Continue'), 'a Continue button');
  noRoleWord(container, 'the Overview of an interrupted run');
  overview.dispose();
  // A pause that was asked for says what it always said.
  const asked = await overviewWith(setup('paused.json'));
  assert.match(asked.textContent, /Paused after round 1 of 3/);
  assert.match(asked.textContent, /the proposer writes a new harness/);
  overview.dispose();
  // Continue: the round resumes where it stopped; no proposer call is promised for it.
  const again = interruptedRun();
  const done = store.startSearch(true);
  const box = await dialog('Continue the run?');
  assert.match(box.textContent, /Interrupted in round 2: the usage limit was reached: You've hit your usage limit\. Everything is saved, including each goal session's thread\./);
  assert.match(box.textContent, /Continue resumes round 2 where it stopped: nothing that finished is repeated, a goal goes on in its thread and a plain call that was running starts again\./);
  assert.doesNotMatch(box.textContent, /the proposer writes a new harness/);
  assert.match(box.textContent, /Pause \(stop and save\) pauses the run at any time with everything saved, work in flight included/);
  noRoleWord(box, 'the Continue dialog of an interrupted run');
  press(box, 'Continue');
  await done;
  assert.deepEqual(posted.map((p) => p.body), [{ kind: 'resume', config: again.context.path }]);
});

await run('Pause (stop and save): the question says what happens, and the button says Pausing while run.py saves', async () => {
  const data = setup('paused.json');
  const job = { id: 'j1', kind: 'search', status: 'running', pid: 4242, command_line: 'python -B run.py search --config w.yaml', started_at: 1791061361 };
  data.state.job = job;
  data.state.live = true;
  data.state.run = { ...clone(data.state.run), paused: null };
  answers['/api/job/stop'] = { id: 'j1', status: 'stopping' };
  const container = await overviewWith(data);
  assert.ok(buttonsOf(container).some((b) => b.textContent === 'Pause (stop and save)'));
  const done = store.stopSearch();
  const box = await dialog('Pause the search (stop and save)?');
  assert.match(box.textContent, /run\.py is interrupted once and given time to save everything: each goal session's thread, the working folders, the calls that finished\./);
  assert.match(box.textContent, /nothing is frozen or killed meanwhile/);
  assert.match(box.textContent, /it never freezes or kills run\.py by itself/);
  assert.match(box.textContent, /If saving takes unusually long \(past 150 seconds\), the page says so and offers Force stop, which you can confirm or leave\./);
  assert.match(box.textContent, /a goal goes on in its thread/);
  noRoleWord(box, 'the Pause dialog');
  press(box, 'Pause (stop and save)');
  await done;
  assert.deepEqual(posted.map((p) => [p.path, p.body]), [['/api/job/stop', { id: 'j1' }]]);
  overview.dispose();
  // While run.py saves, the job is "stopping" and has a time until which it may take. Nothing else is offered yet.
  const saving = setup('paused.json');
  saving.state.job = { ...job, status: 'stopping', stop_requested: true, interrupted_at: 1791061361, pausing_until: 1791061511 };
  saving.state.live = true;
  saving.state.now = 1791061400;
  saving.state.run = { ...clone(saving.state.run), paused: null };
  const again = await overviewWith(saving);
  assert.ok(buttonsOf(again).some((b) => b.textContent === 'Pausing…'), buttonsOf(again).map((b) => b.textContent).join('|'));
  assert.ok(!buttonsOf(again).some((b) => /Force stop/.test(b.textContent)), 'no Force stop before the usual time is over');
  assert.match(again.textContent, /Saving everything: each goal session's thread, the working folders and the calls that finished\. run\.py exits by itself, usually within about 90 seconds/);
  assert.match(again.textContent, /Pausing since .*run\.py is saving everything and will exit by itself/);
  overview.dispose();
});

await run('A pause that takes longer than usual says so and offers Force stop, which asks first; the UI kills nothing by itself', async () => {
  const late = setup('paused.json');
  late.state.job = { id: 'j1', kind: 'search', status: 'stopping', stop_requested: true, pid: 4242, command_line: 'python -B run.py search --config w.yaml',
    started_at: 1791061100, interrupted_at: 1791061361, pausing_until: 1791061511 };
  late.state.live = true;
  late.state.now = 1791061700;
  late.state.run = { ...clone(late.state.run), paused: null };
  answers['/api/job/force-stop'] = { id: 'j1', status: 'stopping' };
  posted.length = 0;
  const container = await overviewWith(late);
  assert.ok(!buttonsOf(container).some((b) => b.textContent === 'Pausing…'), 'no Pausing… button once the usual time is over');
  assert.match(container.textContent, /Still pausing since .*the project is saving its state, which usually takes under 90 seconds\. The UI does nothing on its own: wait for it, or use Force stop above/);
  assert.deepEqual(posted, [], 'looking at the page sent nothing');
  const done = store.forceStopSearch();
  const box = await dialog('Force stop the search?');
  assert.match(box.textContent, /Whatever it has not saved is lost\. Force stop ends run\.py and every model process it started at once, with no chance to save\./);
  assert.match(box.textContent, /saving usually takes under 90 seconds/);
  assert.match(box.textContent, /If you are not sure it is stuck, keep waiting: the pause finishes by itself, also when this page or the UI is closed\./);
  assert.match(box.textContent, /Continue resumes from the last saved state/);
  noRoleWord(box, 'the Force stop dialog');
  // Keep waiting: nothing is sent.
  press(box, 'Keep waiting');
  await done;
  assert.deepEqual(posted, [], 'Keep waiting kills nothing');
  // Confirmed: the one request that kills it.
  const again = store.forceStopSearch();
  const second = await dialog('Force stop the search?');
  press(second, 'Force stop (unsaved work is lost)');
  await again;
  assert.deepEqual(posted.map((p) => [p.path, p.body]), [['/api/job/force-stop', { id: 'j1' }]]);
  // Without a pause that was asked for there is nothing to force-stop.
  overview.dispose();
});

// A search that a terminal started (the UI sees it in the process list) takes the same buttons, and the page shows the pause
// the UI itself relayed to it (the server puts it on the entry: interrupted_at, pausing_until).
const TERMINAL = { pid: 5151, started: 'Sun Oct  4 18:46:48 2026', command: 'python -B run.py search --config w.yaml', config: 'w.yaml', here: true };
function terminalSearch(change) {
  const data = setup('paused.json');
  data.state.job = null;
  data.state.live = true;
  data.state.now = 1791061400;
  data.state.external = [{ ...TERMINAL }];
  data.state.run = { ...clone(data.state.run), paused: null };
  if (change) change(data.state);
  answers['/api/external/stop'] = { ok: true };
  answers['/api/external/force-stop'] = { ok: true };
  return data;
}
const pausesOf = (node) => labels(node).filter((label) => /Paus|Force|Stop/.test(label));

await run('A search that a terminal started is paused, shown pausing and force-stopped through its own pid, with the same words', async () => {
  let data = terminalSearch();
  let container = await overviewWith(data);
  assert.deepEqual(pausesOf(container), ['Pause (stop and save)']);
  assert.equal(store.pausingWords(), '');
  const done = store.stopSearch();
  const box = await dialog('Pause the search (stop and save)?');
  assert.match(box.textContent, /started outside this UI: PID 5151/);
  press(box, 'Pause (stop and save)');
  await done;
  assert.deepEqual(posted.map((p) => [p.path, p.body]), [['/api/external/stop', { pid: 5151, started: TERMINAL.started, config: data.context.path }]]);
  overview.dispose();
  // Once the UI has relayed the interrupt the entry says so: pausing, with nothing to press and nothing killed.
  const asked = { ...TERMINAL, interrupted_at: 1791061361, pausing_until: 1791061511 };
  data = terminalSearch((state) => { state.external = [asked]; });
  container = await overviewWith(data);
  assert.deepEqual(pausesOf(container), ['Pausing…']);
  assert.match(container.textContent, /Pause was sent at /);
  assert.equal(store.pausingWords(), 'Pausing: the project is saving its state…');
  const waiting = store.stopSearch();
  await waiting;
  assert.deepEqual(posted, [], 'a second Pause sends nothing: a second interrupt would end run.py at once');
  overview.dispose();
  // Past the usual time: still pausing, and the one way to end it is a confirmed Force stop.
  data = terminalSearch((state) => { state.external = [asked]; state.now = 1791061700; });
  container = await overviewWith(data);
  assert.deepEqual(pausesOf(container), ['Force stop (unsaved work is lost)']);
  assert.equal(store.pausingWords(), 'Still pausing: the project is saving its state');
  assert.deepEqual(posted, [], 'looking at the page sent nothing');
  const forcing = store.forceStopSearch();
  const question = await dialog('Force stop the search?');
  assert.match(question.textContent, /PID 5151/);
  press(question, 'Force stop (unsaved work is lost)');
  await forcing;
  assert.deepEqual(posted.map((p) => [p.path, p.body]), [['/api/external/force-stop', { pid: 5151, started: TERMINAL.started, config: data.context.path }]]);
  overview.dispose();
});

await run('A pause that run.py was asked for, by a Ctrl+C in a terminal or by a usage limit, is shown as "Pausing: <why>" from pausing.json', async () => {
  const pausing = { kind: 'stopped', detail: 'you stopped the run (Ctrl+C, Stop or SIGTERM)', at: '2026-10-05T10:00:00+00:00' };
  // A search that a terminal started, which this page sent nothing to: only the run's own file says it is pausing.
  let container = await overviewWith(terminalSearch((state) => { state.run.pausing = pausing; }));
  assert.match(container.textContent, /Pausing in round \d+ of \d+/);
  assert.match(container.textContent, /Pausing: it was stopped \(Pause, or Ctrl\+C in a terminal\): you stopped the run \(Ctrl\+C, Stop or SIGTERM\)\. run\.py is saving everything, each goal session's thread included, and will exit by itself/);
  noRoleWord(container, 'the Overview of a run that is pausing');
  overview.dispose();
  // The usage limit that a call met pauses the whole run without anybody pressing anything.
  const limit = { kind: 'usage_limit', detail: "You've hit your usage limit", at: '2026-10-05T10:00:00+00:00' };
  container = await overviewWith(terminalSearch((state) => { state.run.pausing = limit; }));
  assert.match(container.textContent, /Pausing: the usage limit was reached: You've hit your usage limit\./);
  overview.dispose();
  // When this page relayed the pause itself it keeps its own words, and the reason is added to them.
  const asked = { ...TERMINAL, interrupted_at: 1791061361, pausing_until: 1791061511 };
  container = await overviewWith(terminalSearch((state) => { state.external = [asked]; state.run.pausing = pausing; }));
  assert.match(container.textContent, /Pausing: it was stopped .*\.Pausing since .*run\.py is saving everything and will exit by itself/);  // two lines, one after the other
  assert.doesNotMatch(container.textContent, /each goal session's thread included, and will exit by itself; this page shows/);
  overview.dispose();
  // A file that a killed search left behind says nothing about a run that is not running.
  container = await overviewWith(terminalSearch((state) => { state.live = false; state.external = []; state.run.pausing = pausing; }));
  assert.doesNotMatch(container.textContent, /Pausing:|Pausing in round/);
  overview.dispose();
});

await run('The header says how a pause goes, and a job that is only stopping says stopping', async () => {
  const data = terminalSearch();
  store.store.run = data.state;
  assert.equal(store.pausingWords(), '');
  const job = { id: 'j1', kind: 'search', status: 'stopping', stop_requested: true, pid: 4242, started_at: 1791061100 };
  store.store.run = { ...data.state, external: [], job };
  assert.equal(store.pausingWords(), 'Stopping…', 'stopping, but no interrupt was passed on (yet)');
  store.store.run = { ...data.state, external: [], job: { ...job, interrupted_at: 1791061361, pausing_until: 1791061511 } };
  assert.equal(store.pausingWords(), 'Pausing: the project is saving its state…');
  store.store.run = { ...data.state, external: [], now: 1791061700, job: { ...job, interrupted_at: 1791061361, pausing_until: 1791061511 } };
  assert.equal(store.pausingWords(), 'Still pausing: the project is saving its state');
  // Once Force stop was asked for the page says so, and offers nothing more to press.
  const forced = { ...job, interrupted_at: 1791061361, pausing_until: 1791061511, forced: true };
  store.store.run = { ...data.state, external: [], now: 1791061700, job: forced };
  assert.equal(store.pausingWords(), 'Force-stopping: ending the search and everything it started…');
  const container = await overviewWith({ ...data, state: { ...data.state, external: [], now: 1791061700, job: forced } });
  assert.deepEqual(pausesOf(container), ['Force-stopping…']);
  assert.equal(buttonsOf(container).find((b) => b.textContent === 'Force-stopping…').attributes['aria-disabled'], 'true');
  overview.dispose();
  // A job that has ended is not pausing any more, whatever its record kept.
  store.store.run = { ...data.state, external: [], now: 1791061700, job: { ...job, status: 'stopped', interrupted_at: 1791061361, pausing_until: 1791061511 } };
  assert.equal(store.pausingWords(), '');
});

await run('Evaluations saved by a pause and problems stopped at a limit are marked as such, with their reasons', async () => {
  const data = setup('paused.json');
  const state = clone(data.state);
  const entry = state.run.rounds[0];
  Object.assign(entry, { state: 'evaluating', result: null, decision: null, scored: 1 });
  const [first, second, third] = entry.cells.challenger;
  Object.assign(first, { state: 'solving', score: null, category: null, tokens: null, seconds: null, calls: 5, interrupted: true,
    paused: { kind: 'usage_limit', detail: "You've hit your usage limit", at: '2026-10-05T10:00:00+00:00' }, active_seconds: 4000 });
  Object.assign(second, { state: 'scored', score: 0, category: 'LIMIT_EXCEEDED', seconds: 43200, stopped_at: { limit: 'time', limit_value: 43200, used: 43200 } });
  Object.assign(third, { state: 'scored', score: 0, category: 'LIMIT_EXCEEDED', seconds: 900, stopped_at: { limit: 'tokens', limit_value: 3000000, used: 3100000 } });
  state.run.current = { round: 1, stage: 'evaluate' };
  state.run.paused = clone(INTERRUPTED);
  entry.totals = { challenger: { problems: 6, scored: 3, solved: 1, pass: 1, pass_with_fix: 0, reject: 0, harness_failures: 0, limit_exceeded: 2, recorded: false, tokens_weighted: 1, tokens_weighted_solved: 1, seconds: 1, seconds_solved: 1, calls: 5 } };
  const container = await overviewWith({ ...data, state });
  await tick(); await tick();
  const words = container.textContent;
  assert.match(words, /Paused/);
  assert.match(words, /paused \(the usage limit was reached: You've hit your usage limit\)/);
  assert.match(words, /5 base model calls/);
  assert.match(words, /4,?000 ?s? active|1h 06m active/);
  assert.match(words, /Stopped at the limit \(no output\)/);
  assert.match(words, /the time limit of 12h 00m was reached \(used 12h 00m\)/);
  assert.match(words, /the token limit of 3M weighted tokens was reached \(used 3\.1M weighted tokens\)/);
  assert.match(words, /1 evaluation was paused mid-way and is shown below as paused\. Resume continues it where it stopped, not from the start\./);
  assert.match(words, /2 problems were stopped at the time or token limit with no output: scored 0 without a judge call, and not run again by Resume\./);
  assert.match(words, /\(1 pass, 2 stopped at the limit\)/);
  assert.match(words, /paused mid-way; Resume continues it where it stopped/);
  assert.ok(find(container, (e) => /\bs-pause\b/.test(e.attributes.class || '')), 'a paused cell');
  assert.ok(find(container, (e) => /\bs-limit\b/.test(e.attributes.class || '')), 'a limit cell');
  noRoleWord(container, 'the Overview with paused and limit cells');
  overview.dispose();
});

await run('The evaluation drawer: the limits as the workflow set them, what the harness printed (collapsed, with its line count), a paused or limited harness run', async () => {
  setup('paused.json');
  const dir = '/m/harness1/problem_p1/evaluation_harness1_challenger';
  const solver = (extra) => ({ name: 'solver-001', dir: '/s', tokens: null, memory: null, result: { status: 'ok', seconds: 5 }, sandbox: 'codex', started: 1791130000,
    students: [{ model: 'gpt-6.1-sol', backend: 'codex', effort: 'max' }], limits: { max_calls: 0, problem_timeout_seconds: 43200, max_parallel_calls: 2 }, warnings: [], calls: [], work: [],
    state: null, stopped_at: null, log: 'author turn 1\nsecond line\n', log_bytes: 26, log_lines: 2, log_truncated: false, log_path: '/s/harness.log', ...extra });
  const evaluation = (result, solvers) => ({ dir, evaluation: { harness: 'harness1', problem_id: 'p1', role: 'challenger', comparison: 'harness1' }, result, verdict: null, problem: 'S', solution: '', fixed_proof: '',
    tokens: null, models: {}, memory_peak_mb: null, solvers, judges: [], judge_dir: null });
  const open = async (data) => {
    answers['/api/evaluation'] = data;
    drawers.openEvaluation(dir);
    await tick(); await tick();
    const box = dialogs()[dialogs().length - 1];
    tabsOf(box).find((b) => b.textContent.startsWith('Harness run')).click();
    await tick();
    return box;
  };
  // The limits row, the log block and the paused note.
  let box = await open(evaluation({ score: 1, category: 'PASS', seconds: 5, calls: 1, usage: {} }, [solver({}), solver({ name: 'solver-002', result: null, interrupted: true,
    state: { status: 'paused', active_seconds: 3725, tokens_weighted: 99, calls: 2, goal_calls: 1, pause: { kind: 'outage', detail: 'the provider kept failing', at: '2026-10-05T10:00:00+00:00' } },
    log_bytes: null, log: '', log_lines: null })]));
  assert.equal(fact(box, 'Limits'), 'no call limit in the workflow (a harness can have limits of its own), 12h 00m per problem, 2 at a time');
  const log = find(box, (e) => e.tagName === 'DETAILS' && /What the harness printed/.test(e.textContent));
  assert.ok(log, 'the log block');
  assert.equal(find(log, (e) => e.tagName === 'SUMMARY').textContent, 'What the harness printed (harness.log) · 2 lines');
  assert.ok(!('open' in log.attributes), 'collapsed by default');
  assert.equal(find(log, (e) => e.tagName === 'PRE').textContent, 'author turn 1\nsecond line\n');
  assert.equal(box.querySelectorAll('details').filter((e) => /What the harness printed/.test(e.textContent)).length, 1, 'a harness run without the file has no block');
  assert.match(box.textContent, /Paused \(the provider or the network kept failing: the provider kept failing\)\. Everything is saved: Continue resumes this very harness run/);
  assert.equal(fact(box, 'Active time'), '1h 02m (time paused or spent waiting is not counted)');
  noRoleWord(box, 'the harness run tab');
  box.close();
  // A long log: the first 64 KB, and the page says so and offers the file.
  const big = 'x'.repeat(65536);
  box = await open(evaluation({ score: 1, category: 'PASS', seconds: 5, calls: 1, usage: {} }, [solver({ log: big, log_bytes: 200000, log_lines: 5000, log_truncated: true })]));
  assert.match(box.textContent, /5,000 lines/);
  assert.match(box.textContent, /Showing the first 64\.0 KB of 195\.3 KB\./);
  assert.ok(buttonsOf(box).some((b) => b.textContent === 'View'), 'the whole file can be opened');
  box.close();
  // Two token limits and the time limit: the problem was stopped, nothing was judged.
  box = await open(evaluation({ score: 0, category: 'LIMIT_EXCEEDED', seconds: 900, calls: 3, usage: {}, limit: 'tokens', limit_value: 3000000, used: 3100000 },
    [solver({ result: { status: 'limit', seconds: 900, limit: 'tokens', limit_value: 3000000, used: 3100000 }, stopped_at: { limit: 'tokens', limit_value: 3000000, used: 3100000 },
      limits: { max_calls: 0, problem_timeout_seconds: 0, problem_token_limit: 3000000, max_parallel_calls: 2 } })]));
  assert.match(box.textContent, /Stopped at the limit, with no output: the token limit of 3M weighted tokens was reached \(used 3\.1M weighted tokens\)\. Nothing this harness run had produced was used: the problem scored 0 without a judge call\./);
  assert.equal(fact(box, 'Limits'), 'no call limit in the workflow (a harness can have limits of its own), no time limit, 3M weighted tokens per problem, 2 at a time');
  tabsOf(box)[0].click();
  await tick();
  assert.match(box.textContent, /Stopped at the limit, with no output: the token limit of 3M weighted tokens was reached \(used 3\.1M weighted tokens\)\. It scored 0 without a judge call, and nothing it had produced was used\./);
  assert.match(box.textContent, /Stopped at the limit \(no output\)/);
  tabsOf(box).find((b) => b.textContent.startsWith('Judge')).click();
  await tick();
  assert.match(box.textContent, /A problem stopped at a limit is not judged\./);
  noRoleWord(box, 'the evaluation of a problem stopped at a limit');
  box.close();
});

await run('The Problems page (its list, the add form, the statement editor, the answers, an empty folder) says "base model", never "student"', async () => {
  const data = setup('paused.json');
  const fixture = load('problems.json');
  store.store.run = data.state;
  store.store.plan = data.plan;
  answers['/api/problems'] = fixture.problems;
  answers['/api/problem'] = fixture.problem;
  let container = document.createElement('div');
  await problems.render(container, { file: '01_det_par_reach' });
  await tick();
  assert.match(container.textContent, /whose text is the statement the base models read\./);
  assert.match(container.textContent, /the harness, the base models and the judge never see them\./);
  noRoleWord(container, 'a problem with its answers');
  press(container, 'Edit');  // the statement's Edit comes first
  await tick();
  assert.match(container.textContent, /Exactly what the base models will read\. It must not be empty\./);
  noRoleWord(container, 'the statement editor');
  problems.dispose();
  container = document.createElement('div');
  await problems.render(container, {});
  await tick();
  press(container, 'Add problem');
  await tick();
  assert.match(container.textContent, /Exactly what the base models will read\. It must not be empty\./);
  noRoleWord(container, 'the add form');
  problems.dispose();
  // A folder without a problem says how a problem file is written.
  answers['/api/problems'] = { ...clone(fixture.problems), problems: [], errors: [], ignored: [] };
  container = document.createElement('div');
  await problems.render(container, {});
  await tick();
  assert.match(container.textContent, /the text is the exact statement the base models read \(UTF-8, Markdown and LaTeX are fine\)\./);
  noRoleWord(container, 'an empty problem folder');
  problems.dispose();
});

await run('The Guide says "base model", never "student", in its text and in its folder layout', async () => {
  const guide = await import(UI + 'views/guide.js');
  const container = document.createElement('div');
  await guide.render(container);
  const words = container.textContent;
  assert.match(words, /tells weaker models \(the base models\) how to attack proof problems/);
  assert.match(words, /every base model trajectory, every verdict/);
  assert.match(words, /starts a fresh base model session and returns its final text/);
  assert.match(words, /each kind of token counted with the base model's token weight/);
  assert.match(words, /the harness alone decides what the base models are told/);
  assert.match(words, /Base models, through Codex or Claude Code\. Sent: exactly the text the harness passes to llm, and the results of the file tools a base model uses in its folder\./);
  assert.match(words, /A base model call that fails for a reason that may pass \(the provider unavailable or overloaded, the network, a startup stall\) is tried again after 30 seconds, 1 minute, 2 minutes and then every 5 minutes/);
  assert.match(words, /If the failure lasts beyond that, or as soon as the usage limit is reached, the whole run pauses with everything saved and Continue resumes it\./);
  assert.doesNotMatch(words, /up to 6 times|1, 5, 15 and then 30 minutes|waits \(listed on the Overview, with Retry now\)/);
  assert.match(words, /seeds\/goal: one goal run of the problem/);
  assert.match(words, /LIMIT_EXCEEDED: score 0 without a judge call/);
  assert.match(words, /one base model call each, same files as a proposal/);
  assert.match(words, /score, category, base model calls, tokens by kind, time and memory/);
  noRoleWord(container, 'the Guide');
});

await run('The Harnesses page and the Scoreboard say "base model", never "student", for the calls of a harness', async () => {
  const evaluation = (problem) => ({ problem, comparison: 'harness1', role: 'challenger', dir: `/m/harness1/problem_${problem}/evaluation_harness1_challenger`,
    scored: true, counted: true, score: 1, category: 'PASS', seconds: 30, tokens: { weighted: 1200, total: 2000 }, models: { 'gpt-6.1-sol': { calls: 2, tokens: null } }, memory_peak_mb: 100 });
  const rows = [evaluation('p1'), evaluation('p2')];
  const stats = { evaluations: 2, problems: 2, solved: 2, pass: 2, pass_with_fix: 0, reject: 0, failures: 0, seconds: 60, seconds_solved: 60, calls: 4,
    tokens_total: 4000, tokens_weighted: 2400, tokens_total_solved: 4000, tokens_weighted_solved: 2400, memory_peak_mb: 100, memory_peak_mb_max: 100, memory_peak_mb_solved: 100 };
  const harness = { name: 'harness1', number: 1, dir: '/m/harness1', run_id: 'r1', iteration: 1, origin: 'seeded', seed: '/seeds/tcs', has_source: true, files: ['harness.py'],
    status: null, result: null, decision: null, faced: null, proposals: 0, evaluations: rows, stats, created: 1 };
  setup('paused.json');
  answers['/api/harnesses'] = { memory_dir: '/m', harnesses: [harness], runs: { r1: { name: 'run', dir: '/r' } }, current_run: 'r1', best: null };
  answers['/api/problems'] = { problems: [] };
  answers['/api/harness'] = { name: 'harness1', dir: '/m/harness1', origin: { run_id: 'r1', iteration: 1 }, kind: 'seeded', seed: '/seeds/tcs', seed_files: [], result: null, decision: null,
    faced: null, batch: ['p1', 'p2'], files: [{ name: 'harness.py', size: 10, path: '/m/harness1/src/harness.py', text: 'def solve(problem, llm):\n    return llm(problem)\n', truncated: false }],
    integrity: null, rationale: 'Copied from the seed.', proposals: [], evaluations: rows, stats, memory_index: null };
  const board = await import(UI + 'views/scoreboard.js');
  let container = document.createElement('div');
  await board.render(container);
  await tick(); await tick();
  assert.ok(find(container, (e) => e.tagName === 'TH' && e.textContent === 'Base model calls'), 'the Scoreboard column');
  noRoleWord(container, 'the Scoreboard');
  board.dispose();
  const harnesses = await import(UI + 'views/harnesses.js');
  for (const tab of ['code', 'rationale', 'diff', 'evaluations', 'proposal']) {
    container = document.createElement('div');
    await harnesses.render(container, { name: 'harness1', tab });
    await tick(); await tick(); await tick();
    assert.match(container.textContent, /; 4 base model calls/, tab);
    if (tab === 'evaluations') assert.match(container.textContent, /\(4K tokens\), 1m 00s, 100 MB mean peak memory, 4 base model calls\./);
    noRoleWord(container, `the Harnesses page, the ${tab} tab`);
    harnesses.dispose();
  }
});

await run('Solve one (its form, its results and the question before a real solve) says "base model", never "student"', async () => {
  const solveView = await import(UI + 'views/solve.js');
  const fixture = load('problems.json');
  const solved = { name: '01_det_par_reach-20261004', dir: '/s/01_det_par_reach-20261004', running: false, judges: [], proof: 'P', proof_bytes: 1, problem: 'S', log: '', log_bytes: 0,
    info: { problem: '01_det_par_reach', harness: { kind: 'memory', name: 'harness1' } }, tokens: { weighted: 1000 }, memory: null,
    result: { status: 'ok', calls: 3, seconds: 20, sandbox: 'codex', warnings: [], usage: { 'gpt-6.1-sol': { calls: 3, backend: 'codex', input: 100, cached: 0, cache_write: 0, output: 10, reasoning: 0 } } },
    model_tokens: { 'gpt-6.1-sol': usage.breakdown({ input: 100, cached: 0, cache_write: 0, output: 10, reasoning: 0 }, usage.FALLBACK_WEIGHTS) } };
  for (const [name, change] of [['stand-in models', null], ['real models', realModels]]) {
    const data = setup('paused.json', change);
    store.store.run = data.state;
    store.store.plan = data.plan;
    answers['/api/harnesses'] = { memory_dir: '/m', harnesses: [{ name: 'harness1', iteration: 1, has_source: true }], best: 'harness1' };
    answers['/api/problems'] = { problems: fixture.problems.problems };
    answers['/api/solves'] = { solves: [solved] };
    const container = document.createElement('div');
    await solveView.render(container, {});
    await tick(); await tick();
    const words = container.textContent;
    assert.match(words, /Base models: gpt-6\.1-sol \(codex, effort max\) and claude-opus-5-5 \(claude, effort max\)\./, name);
    assert.match(words, /Solve is `run\.py solve`: the base models, limits and sandbox of the selected workflow file/, name);
    assert.ok(find(container, (e) => e.tagName === 'TH' && e.textContent === 'Base model'), 'the table of tokens per model: ' + name);
    assert.ok(readable(container).some((piece) => /with the base models, limits and sandbox of the selected workflow file\. No judge\.$/.test(piece)), 'the Solve button tip: ' + name);
    noRoleWord(container, `Solve one with ${name}`);
    press(container, 'Solve');
    const box = await dialog('Solve 01_det_par_reach?');
    assert.match(box.textContent, name === 'real models'
      ? /This makes real base model calls \(tokens, and the account's weekly limit\): gpt-6\.1-sol through the Codex CLI to OpenAI and claude-opus-5-5 through Claude Code to Anthropic\./
      : /Offline stand-ins: the base models of this workflow are local programs\./, name);
    noRoleWord(box, `the question before a solve with ${name}`);
    press(box, 'Cancel');
    await tick();
    solveView.dispose();
  }
  // Without a results list: the empty state says what a solve shows.
  answers['/api/solves'] = { solves: [] };
  const container = document.createElement('div');
  await solveView.render(container, {});
  await tick(); await tick();
  assert.match(container.textContent, /its tokens per base model and, when you ask for it, the critic's verdict\./);
  noRoleWord(container, 'Solve one without results');
  solveView.dispose();
});

await run('System (the command-line tools it lists) says "base model", never "student"', async () => {
  const systemView = await import(UI + 'views/system.js');
  setup('paused.json');
  store.store.boot = load('boot.json');
  store.store.doctor = { ready: true, runner: '/usr/bin/python', chosen: null, candidates: [], venv: { exists: true },
    tools: { codex: { path: '/usr/bin/codex', version: '0.9' }, claude: { path: '/usr/bin/claude', version: '2.1' }, pdftotext: {}, git: {} },
    environment: { OPENAI_API_KEY: false }, ui_python: { version: '3.11', executable: '/usr/bin/python' } };
  answers['/api/jobs'] = { jobs: [] };
  const container = document.createElement('div');
  await systemView.render(container);
  await tick(); await tick();
  assert.match(container.textContent, /the judge \(codex backend\), the base model when its backend is codex, and the OS sandboxes/);
  assert.match(container.textContent, /The proposer or a base model when its backend is claude \(Claude Code\)\./);
  noRoleWord(container, 'System');
  systemView.dispose();
  store.store.doctor = null;
});

await run('System: a search that is pausing is shown as pausing, and Force stop appears only once the usual time is over and asks first', async () => {
  const systemView = await import(UI + 'views/system.js');
  setup('paused.json');
  store.store.boot = load('boot.json');
  store.store.doctor = { ready: true, runner: '/usr/bin/python', chosen: null, candidates: [], venv: { exists: true },
    tools: { codex: { path: '/usr/bin/codex', version: '0.9' }, claude: { path: '/usr/bin/claude', version: '2.1' }, pdftotext: {}, git: {} },
    environment: { OPENAI_API_KEY: false }, ui_python: { version: '3.11', executable: '/usr/bin/python' } };
  const job = { id: 'j1', kind: 'search', title: 'Search', status: 'stopping', stop_requested: true, started_at: 1791061100, pid: 4242, descendants: 3, strays: [],
    interrupted_at: 1791061361, pausing_until: 1791061511 };
  answers['/api/job/force-stop'] = { id: 'j1', status: 'stopping' };
  posted.length = 0;
  // Within the usual time: it is pausing, and the only thing the page does is show it.
  answers['/api/jobs'] = { jobs: [job], external: [], now: 1791061400 };
  let container = document.createElement('div');
  await systemView.render(container);
  await tick(); await tick();
  assert.ok(container.textContent.includes('pausing') && !container.textContent.includes('still pausing'), 'shown as pausing');
  assert.ok(!buttonsOf(container).some((b) => /Force stop/.test(b.textContent)), 'no Force stop within the usual time');
  noRoleWord(container, 'System with a job that is pausing');
  systemView.dispose();
  // Past it: still pausing, with Force stop, which asks before anything is sent.
  answers['/api/jobs'] = { jobs: [job], external: [], now: 1791061700 };
  container = document.createElement('div');
  await systemView.render(container);
  await tick(); await tick();
  assert.match(container.textContent, /still pausing/);
  const force = buttonsOf(container).find((b) => b.textContent === 'Force stop');
  assert.ok(force, buttonsOf(container).map((b) => b.textContent).join('|'));
  force.click();
  const box = await dialog('Force stop the search?');
  assert.deepEqual(posted, [], 'the question comes first');
  press(box, 'Keep waiting');
  await tick(); await tick();
  assert.deepEqual(posted, [], 'Keep waiting sends nothing');
  force.click();
  press(await dialog('Force stop the search?'), 'Force stop (unsaved work is lost)');
  await tick(); await tick();
  assert.deepEqual(posted.map((p) => [p.path, p.body]), [['/api/job/force-stop', { id: 'j1' }]]);
  systemView.dispose();
  store.store.doctor = null;
});

await run('The dialogs of the Overview that name the models ("Evaluate the added problems now", the offline demo) say "base model", never "student"', async () => {
  for (const [name, change] of [['stand-in models', null], ['real models', realModels]]) {
    const container = await overviewWith(addedRun(change));
    press(addedCard(container), START);
    const box = await dialog('Evaluate the added problems now?');
    if (name === 'real models') {
      assert.match(box.textContent, /The base model and the judge go through Codex CLI to OpenAI/);
      assert.match(box.textContent, /First base model: gpt-6\.1-sol, effort max/);
      assert.match(box.textContent, /Second base model: claude-opus-5-5, effort max/);
    }
    noRoleWord(box, 'the dialog that evaluates the added problems, with ' + name);
    press(box, 'Cancel');
    await tick(); await tick();
    overview.dispose();
  }
  setup('paused.json');
  const done = store.runDemo();
  const demo = await dialog('Run the offline demo?');
  assert.match(demo.textContent, /replaces every model, the proposer, both base models and the judge, with small local programs\./);
  noRoleWord(demo, 'the offline demo dialog');
  press(demo, 'Cancel');
  await done;
});

// What the drawings above cannot reach (main.js starts the whole app when it is loaded, so its banners cannot be drawn
// in node; some strings sit in branches the fixtures never take) is read as source.
await run('No page source writes "student" as prose: labels, tips, help texts and comments say "base model"', async () => {
  const root = new URL('../../static/', import.meta.url);
  const sources = [];
  const walk = (dir) => {
    for (const item of fs.readdirSync(dir, { withFileTypes: true })) {
      const next = new URL(item.name + (item.isDirectory() ? '/' : ''), dir);
      if (item.isDirectory()) walk(next);
      else if (/\.(js|html|css)$/.test(item.name)) sources.push(next);
    }
  };
  walk(root);
  assert.ok(sources.length >= 15, 'the page sources were found: ' + sources.length);
  // English prose only: a label or the start of a sentence (Student, Students), the word after a determiner or a
  // preposition, and the possessive. The identifiers (student, students, studentName, ...) and the role value
  // 'student' of the records and the API stay as they are.
  const prose = [/\bStudents?\b/g, /\b(?:the|a|an|each|every|first|second|its|their|this|that|these|those|per|no|both|two|default|any|either|like|than)\s+students?\b/gi,
    /\bstudents?(?:'s\b|\\'|'\s+[a-z])/gi];
  const found = [];
  for (const file of sources) {
    fs.readFileSync(file, 'utf8').split('\n').forEach((line, index) => {
      for (const pattern of prose) for (const match of line.matchAll(pattern)) found.push(`${file.pathname.split('/static/')[1]}:${index + 1}: ${match[0]}`);
    });
  }
  assert.deepEqual(found, []);
  // main.js has no use for the word at all.
  assert.doesNotMatch(fs.readFileSync(new URL('main.js', root), 'utf8'), /student/i);
});

// ------------------------------------------------------------------ Start research
// `run.py research` collects papers before a run. The dialog says what it will do (the task, the number to keep, the
// researcher, the papers folder and the Trash) and sends what was typed; a search that runs on the workflow file is only
// warned about. The Overview offers it beside the search, and its Research card shows the job: Pause (one interrupt),
// Pausing, Force stop once the usual time is over, and afterwards index.md, the prompt sent and the answer.
const RESEARCH = {
  error: '', task: 'A harness for mathematical research, emphasizing open problems.', keep_top: 10, papers_dir: '/r/e2e/papers',
  papers: { count: 3, names: ['INDEX.md', 'files', 'notes'] }, records_dir: '/r/e2e/research',
  researcher: { backend: 'claude', model: 'claude-opus-5-5', effort: 'max', ultracode: true, web_search: 'live', network: true },
};
function researchSetup(change, info) {
  const data = setup('paused.json', change);
  answers['/api/research'] = { ...clone(RESEARCH), ...(info || {}) };
  return data;
}

await run('Start research: the dialog shows the task, the number, the researcher, the papers folder and the Trash, then sends them', async () => {
  const data = researchSetup(realModels);
  const done = store.startResearch();
  const box = await dialog('Start research?');
  const words = box.textContent;
  assert.match(words, /Everything now in \/r\/e2e\/papers \(except \.gitkeep\) will be moved to the Trash, not deleted\./);
  assert.match(words, /It holds 3 entries now: INDEX\.md, files, notes\./);
  assert.match(words, /If the move fails, nothing is deleted and the research does not start\./);
  assert.match(words, /Researcher: Claude Code · claude-opus-5-5 · effort max · ultracode \(the proposer's settings/);
  assert.match(words, /Papers folder: \/r\/e2e\/papers/);
  assert.match(words, /This makes real model calls: one long agent session of the researcher through Claude Code to Anthropic, with hosted web search live and shell network on\./);
  assert.match(words, /\/r\/e2e\/research\/<time>\/, where call-001\/prompt\.txt is the exact prompt sent/);
  assert.doesNotMatch(words, /A search is running/);
  assert.equal(field(box, 'researchTask').value, RESEARCH.task);
  assert.equal(field(box, 'keepTop').value, '10');
  field(box, 'researchTask').value = 'Proof search with two model families';
  field(box, 'keepTop').value = '7';
  press(box, 'Start research');
  await done;
  assert.deepEqual(posted.map((p) => [p.path, p.body]),
    [['/api/job/start', { kind: 'research', config: data.context.path, task: 'Proof search with two model families', keep_top: 7 }]]);
});

await run('Start research: Keep the top must be a whole number from 1 and the task cannot be empty; the dialog stays open', async () => {
  researchSetup();
  const done = store.startResearch();
  const box = await dialog('Start research?');
  assert.match(box.textContent, /Offline\. The researcher is a local stand-in program/);
  const keep = field(box, 'keepTop');
  for (const value of ['0', '2.5', '', 'ten', '-3']) {
    keep.value = value;
    press(box, 'Start research');
    await tick();
    assert.ok(box.open, 'the dialog stays open for ' + JSON.stringify(value));
    assert.match(box.textContent, /Keep the top: enter a whole number from 1 up\./);
  }
  keep.value = '3';
  field(box, 'researchTask').value = '  \n ';
  press(box, 'Start research');
  await tick();
  assert.ok(box.open, 'the dialog stays open for an empty task');
  assert.match(box.textContent, /Task: enter what the researcher should search for\./);
  press(box, 'Cancel');
  await done;
  assert.deepEqual(posted, []);
});

await run('Start research while a search runs on the workflow file: a warning, and it starts all the same', async () => {
  const data = researchSetup((d) => { d.state.live = true; });
  const done = store.startResearch();
  const box = await dialog('Start research?');
  assert.match(box.textContent, /A search is running on this workflow file\. Its proposer reads \/r\/e2e\/papers, which research empties and fills anew while it works/);
  assert.match(box.textContent, /may find the library half-filled\. Research starts anyway if you go on\./);
  assert.doesNotMatch(box.textContent, /adds to|has added/);
  press(box, 'Start research');
  await done;
  assert.deepEqual(posted.map((p) => p.body), [{ kind: 'research', config: data.context.path, task: RESEARCH.task, keep_top: 10 }]);
});

await run('Start research while another workflow file\'s search uses the papers folder, or a research started in a terminal runs: warnings, and it starts all the same', async () => {
  const data = researchSetup(null, { searches: ['/r/other/workflow.yaml'],
    running: { dir: '/r/e2e/research/2026-10-06_20-11-37', pid: 12007, started: '2026-10-06T18:11:37+00:00' } });
  const done = store.startResearch();
  const box = await dialog('Start research?');
  assert.match(box.textContent, /A search is running that uses this papers folder \(\/r\/other\/workflow\.yaml\)\. Its proposer reads \/r\/e2e\/papers, which/);
  assert.match(box.textContent, /A research on this papers folder is running now \(PID 12007, records \/r\/e2e\/research\/2026-10-06_20-11-37\)\. A second one moves what the first has downloaded so far to the Trash/);
  press(box, 'Start research');
  await done;
  assert.deepEqual(posted.map((p) => p.body), [{ kind: 'research', config: data.context.path, task: RESEARCH.task, keep_top: 10 }]);
});

await run('Start research without a papers folder says why it cannot run, and starts nothing', async () => {
  researchSetup(null, { papers_dir: '', papers: { count: 0, names: [] } });
  const done = store.startResearch();
  const box = await dialog('Cannot start research');
  assert.match(box.textContent, /sets no papers folder \(Settings > Proposer > Research library, proposer\.papers_dir\)/);
  press(box, 'Close');
  await done;
  assert.deepEqual(posted, []);
});

const researchCard = (container) => find(container, (e) => e.tagName === 'SECTION' && e.dataset.card === 'research');
const startResearchButton = (container) => buttonsOf(container).find((b) => b.textContent === 'Start research');
const NOW = 1791061400;
const researchJobOf = (extra) => ({ id: 'r1', kind: 'research', status: 'running', pid: 4242, started_at: NOW - 600, ended_at: null,
  command_line: 'python -B run.py research --config w.yaml --task=T --keep-top 10', config: '/r/e2e/workflow.yaml', ...extra });
const researchRecordOf = (extra) => ({ dir: '/r/e2e/research/2026-10-06_20-15-00', written: NOW - 599, task: 'A harness for mathematical research',
  keep_top: 10, papers_dir: '/r/e2e/papers', researcher: { backend: 'claude', model: 'claude-opus-5-5', effort: 'max', ultracode: true },
  started: '2026-10-06T20:15:00+00:00', trash: null, status: null, reason: null, warnings: [], files: null, finished: null,
  prompt: '/r/e2e/research/2026-10-06_20-15-00/call-001/prompt.txt', response: null, stderr: null, ...extra });
function researchState(now, job, record, index, diagnosis) {
  const data = setup('paused.json');
  data.state.now = now;
  data.state.research = { job, record, own: Boolean(record), papers_dir: '/r/e2e/papers', records_dir: '/r/e2e/research', index, ...(diagnosis ? { diagnosis } : {}) };
  return data;
}

await run('The Overview offers Start research beside the search, and shows the Research card only once there is a research', async () => {
  let container = await overviewWith(setup('paused.json'));
  assert.ok(labels(container).includes('Continue'), labels(container).join('|'));
  assert.ok(startResearchButton(container), 'a Start research button');
  assert.notEqual(startResearchButton(container).getAttribute('aria-disabled'), 'true');
  assert.equal(researchCard(container).hidden, true);
  overview.dispose();
  container = await overviewWith(researchState(NOW, null, null, null));
  assert.equal(researchCard(container).hidden, true);
  overview.dispose();
});

await run('The Research card: a running research is paused with one interrupt, shows Pausing, and offers Force stop (which asks first) once the usual time is over', async () => {
  let container = await overviewWith(researchState(NOW, researchJobOf(), researchRecordOf(), null));
  let card = researchCard(container);
  assert.equal(card.hidden, false);
  assert.match(card.textContent, /running/);
  assert.match(card.textContent, /Researching\. What was in \/r\/e2e\/papers went to the Trash first, and the researcher is filling it anew/);
  assert.match(card.textContent, /Task: A harness for mathematical research/);
  assert.match(card.textContent, /Keeps the top 10 · researcher Claude Code · claude-opus-5-5 · effort max · ultracode/);
  assert.match(card.textContent, /running for 10m 00s/);
  assert.deepEqual(labels(card), ['Pause (stop and save)', 'Prompt sent', 'Output']);
  // One research per papers folder: Start research waits for this one.
  assert.equal(startResearchButton(container).getAttribute('aria-disabled'), 'true');
  answers['/api/job/stop'] = { id: 'r1', status: 'stopping' };
  press(card, 'Pause (stop and save)');
  const box = await dialog('Pause the research (stop and save)?');
  assert.match(box.textContent, /started from this UI: PID 4242/);
  assert.match(box.textContent, /run\.py research is interrupted once: it ends the researcher's session, writes its records and exits by itself\./);
  assert.match(box.textContent, /A research is not continued: Start research again to redo it/);
  press(box, 'Pause (stop and save)');
  await tick(); await tick();
  assert.deepEqual(posted.map((p) => [p.path, p.body]), [['/api/job/stop', { id: 'r1' }]]);
  overview.dispose();
  // The interrupt was sent: Pausing, and nothing to press within the usual time.
  const asked = researchJobOf({ status: 'stopping', stop_requested: true, interrupted_at: NOW - 30, pausing_until: NOW + 120 });
  container = await overviewWith(researchState(NOW, asked, researchRecordOf(), null));
  card = researchCard(container);
  assert.match(card.textContent, /pausing/);
  assert.match(card.textContent, /Pausing since .*it ends the session, writes its records and exits by itself\./);
  assert.ok(labels(card).includes('Pausing…'), labels(card).join('|'));
  assert.ok(!labels(card).some((label) => /Force stop/.test(label)), 'no Force stop yet');
  overview.dispose();
  // Past it: Force stop, which asks first; Keep waiting sends nothing.
  const late = researchState(NOW + 200, asked, researchRecordOf(), null);
  answers['/api/job/force-stop'] = { id: 'r1', status: 'stopping' };
  container = await overviewWith(late);
  card = researchCard(container);
  assert.match(card.textContent, /Still pausing since .*The UI does nothing on its own/);
  press(card, 'Force stop (unsaved work is lost)');
  let force = await dialog('Force stop the research?');
  assert.match(force.textContent, /Force stop ends run\.py research and every model process it started at once, with no chance to save\./);
  assert.match(force.textContent, /The papers folder keeps what was downloaded so far\. A research is not continued/);
  assert.doesNotMatch(force.textContent, /Continue resumes/);
  press(force, 'Keep waiting');
  await tick(); await tick();
  assert.deepEqual(posted, [], 'Keep waiting sends nothing');
  press(researchCard(container), 'Force stop (unsaved work is lost)');
  force = await dialog('Force stop the research?');
  press(force, 'Force stop (unsaved work is lost)');
  await tick(); await tick();
  assert.deepEqual(posted.map((p) => [p.path, p.body]), [['/api/job/force-stop', { id: 'r1' }]]);
  overview.dispose();
});

await run('The Research card after it ended: index.md to open, a missing index.md warned about, a pause with its reason, a failure explained', async () => {
  const ended = researchJobOf({ status: 'finished', exit_code: 0, ended_at: NOW - 60 });
  const complete = researchRecordOf({ status: 'complete', files: ['index.md', 'a.pdf', 'b.pdf'], finished: '2026-10-06T20:59:00+00:00',
    response: '/r/e2e/research/2026-10-06_20-15-00/call-001/response.txt' });
  const finished = researchState(NOW, ended, complete, '/r/e2e/papers/index.md');
  answers['/api/file'] = { path: '/r/e2e/papers/index.md', size: 40, offset: 0, text: '# Sources kept\n\n| rank | title |\n| --- | --- |\n', more: false };
  let container = await overviewWith(finished);
  let card = researchCard(container);
  assert.match(card.textContent, /finished/);
  assert.match(card.textContent, /Research finished: 3 files in \/r\/e2e\/papers\. index\.md summarizes the sources kept and ranks them\./);
  assert.match(card.textContent, /took 9m 00s/);
  assert.match(card.textContent, /Records: \/r\/e2e\/research\/2026-10-06_20-15-00/);
  assert.deepEqual(labels(card), ['Open index.md', 'Prompt sent', 'Answer', 'Output']);
  assert.notEqual(startResearchButton(container).getAttribute('aria-disabled'), 'true');  // It may run again.
  press(card, 'Open index.md');
  const drawer = await dialog('index.md');
  assert.match(drawer.textContent, /Sources kept/);
  drawer.close();
  overview.dispose();
  // Finished without an index.md, as a real research recorded it: a warning, not a failure, with what went to the
  // Trash, run.py's own warning and the CLI's messages (here: the CLI ended the session's background tasks).
  const empty = researchRecordOf({ status: 'complete', files: [], finished: '2026-10-06T20:27:45+00:00',
    warnings: ['the researcher wrote no index.md in /r/e2e/papers'], trash: { moved: ['INDEX.md', 'notes'], destination: 'the macOS Trash', error: null },
    response: '/r/e2e/research/2026-10-06_20-15-00/call-001/response.txt', stderr: '/r/e2e/research/2026-10-06_20-15-00/call-001/stderr.txt' });
  const withoutIndex = researchState(NOW, ended, empty, null);
  answers['/api/file'] = { path: empty.stderr, size: 90, offset: 0, text: 'Background tasks still running after 600s; terminating.\n', more: false };
  container = await overviewWith(withoutIndex);
  card = researchCard(container);
  assert.match(card.textContent, /finished with warnings/);  // Not the plain 'finished' of a research that did its work.
  assert.match(card.textContent, /Research finished: 0 files in \/r\/e2e\/papers\. \/r\/e2e\/papers holds no index\.md: the researcher did not write one\./);
  assert.match(card.textContent, /run\.py research warned: the researcher wrote no index\.md in \/r\/e2e\/papers/);
  assert.match(card.textContent, /Moved to the macOS Trash first: INDEX\.md, notes\./);
  assert.deepEqual(labels(card), ['Prompt sent', 'Answer', 'CLI messages', 'Output']);
  press(card, 'CLI messages');
  const messages = await dialog('stderr.txt');
  assert.match(messages.textContent, /Background tasks still running after 600s; terminating\./);
  messages.close();
  overview.dispose();
  // Paused: why, what is kept, and that it is started again rather than continued.
  const paused = researchRecordOf({ status: 'paused', reason: 'the usage limit was reached', files: ['a.pdf'] });
  container = await overviewWith(researchState(NOW, researchJobOf({ status: 'stopped', stop_requested: true, exit_code: 0, ended_at: NOW - 60 }), paused, null));
  card = researchCard(container);
  assert.match(card.textContent, /paused/);
  assert.match(card.textContent, /Research paused: the usage limit was reached\. The papers folder keeps what was downloaded so far\. A research is not continued: Start research again to redo it/);
  overview.dispose();
  // Failed after it started (result.json status failed): run.py's own error.
  const failed = researchRecordOf({ status: 'failed', error: 'Codex did not complete successfully', files: [] });
  container = await overviewWith(researchState(NOW, researchJobOf({ status: 'failed', exit_code: 1, ended_at: NOW - 30 }), failed, null));
  card = researchCard(container);
  assert.match(card.textContent, /Research failed: Codex did not complete successfully\. The papers folder keeps whatever was downloaded before/);
  overview.dispose();
  // Ended before it wrote a result (run.py refused it, say): the end of its log says why.
  const diagnosis = { summary: 'Error: proposer.papers_dir is blank: there is no papers folder to fill.', hints: [], exit_code: 1 };
  container = await overviewWith(researchState(NOW, researchJobOf({ status: 'failed', exit_code: 1, ended_at: NOW - 5 }), null, null, diagnosis));
  card = researchCard(container);
  assert.match(card.textContent, /failed/);
  assert.match(card.textContent, /The research did not finish: Error: proposer\.papers_dir is blank/);
  assert.deepEqual(labels(card), ['Output']);
  noRoleWord(card, 'the Research card');
  overview.dispose();
});

await run('The Research card of a research that collected nothing: failed, with its final message, the warnings, the call files and the call page', async () => {
  const ended = researchJobOf({ status: 'failed', exit_code: 1, ended_at: NOW - 60 });
  const base = '/r/e2e/research/2026-10-06_20-15-00/call-001/';
  const failed = researchRecordOf({ status: 'failed', files: [], error: 'the researcher collected nothing: /r/e2e/papers holds no files',
    warnings: ['the CLI ended background work that was still running (Background tasks still running after 600s; terminating.); what it had not finished is lost'],
    final_message: 'The search is still running. When it finishes, I will write index.md.\n',
    response: base + 'response.txt', stderr: base + 'stderr.txt', reasoning: base + 'reasoning.md', call_warnings: base + 'warnings.json',
    call: 'r:2026-10-06_20-15-00/call-001' });
  let container = await overviewWith(researchState(NOW, ended, failed, null));
  let card = researchCard(container);
  assert.match(card.textContent, /failed/);
  assert.match(card.textContent, /Research failed: the researcher collected nothing: \/r\/e2e\/papers holds no files\./);
  assert.match(card.textContent, /run\.py research warned: the CLI ended background work that was still running/);
  assert.match(card.textContent, /The researcher's final message: The search is still running\. When it finishes, I will write index\.md\./);
  assert.deepEqual(labels(card), ['Prompt sent', 'Answer', 'CLI messages', 'Reasoning', 'Call warnings', 'Call page', 'Output']);
  answers['/api/file'] = { path: base + 'warnings.json', size: 40, offset: 0, text: '{"killed_tasks": ["wf1 (sweep)"]}', more: false };
  press(card, 'Call warnings');
  const shown = await dialog('warnings.json');
  assert.match(shown.textContent, /killed_tasks/);
  shown.close();
  noRoleWord(card, 'the Research card');
  overview.dispose();
  // Finished, with warnings: the badge says so, and the files are counted in the folder the research wrote to.
  const warned = researchRecordOf({ status: 'complete', files: ['index.md', 'a.pdf'], papers_dir: '/r/e2e/papers-of-the-record',
    warnings: ['/r/e2e/papers holds 3 entries besides index.md, more than the top 2 asked for: a.pdf, b.pdf, c.pdf'] });
  container = await overviewWith(researchState(NOW, researchJobOf({ status: 'finished', exit_code: 0, ended_at: NOW - 60 }), warned, '/r/e2e/papers/index.md'));
  card = researchCard(container);
  assert.match(card.textContent, /finished with warnings/);
  assert.match(card.textContent, /Research finished: 2 files in \/r\/e2e\/papers-of-the-record\. index\.md summarizes the sources kept/);
  assert.match(card.textContent, /run\.py research warned: \/r\/e2e\/papers holds 3 entries besides index\.md/);
  overview.dispose();
});

await run('Settings, prompt files: the research prompt says who reads it, warns about a missing placeholder and still saves; the judge template refuses', async () => {
  const settingsView = await import(UI + 'views/settings.js');
  const data = setup('paused.json');
  store.store.boot = load('boot.json');
  store.store.run = data.state;
  const research = { path: 'prompts/research.md', title: 'Research prompt (Start research)', identity: 'research', blocks_resume: false,
    identity_text: 'Start research only (run.py research): no search reads it', placeholders: ['{task}', '{keep_top}', '{papers_dir}', '{date}'],
    filled_by: 'run.py research', placeholders_help: 'run.py research replaces {task} with the task of the Start research dialog.',
    help: 'The whole prompt of Start research.', text: 'Find {task}; keep the top {keep_top} in {papers_dir} ({date}).\n', size: 60, changed: false, committed: true };
  const judge = { path: 'judge/prompts/critic_input.md', title: 'Judge: input template', identity: 'judge', blocks_resume: true,
    identity_text: 'the judge in a run\'s identity', placeholders: ['{instructions}', '{statement}', '{solution}'], filled_by: 'The judge', strict: true,
    help: 'The judge\'s whole prompt.', text: '{instructions}\n{statement}\n{solution}\n', size: 40, changed: false, committed: true };
  answers['/api/prompts'] = { prompts: [research, judge] };
  answers['/api/prompt/save'] = (url, options) => ({ prompts: [{ ...research, text: JSON.parse(options.body).text }, judge] });
  const container = document.createElement('div');
  await settingsView.render(container, { tab: 'prompts' });
  await tick(); await tick();
  const entry = (title) => buttonsOf(container).find((b) => b.textContent.startsWith(title));
  entry('Research prompt (Start research)').click();
  assert.match(container.textContent, /Used only by Start research\. No search reads this file/);
  assert.match(container.textContent, /Placeholders: run\.py research replaces \{task\}/);
  let area = find(container, (e) => e.tagName === 'TEXTAREA');
  area.value = 'Find {task}; keep the top {keep_top} in {papers_dir}.\n';
  area.dispatch('input');
  assert.match(container.textContent, /Not in the text: \{date\}\. run\.py research fills in each of \{task\}, \{keep_top\}, \{papers_dir\}, \{date\}; one that is not in the text is not filled in/);
  const save = buttonsOf(container).find((b) => b.textContent === 'Save');
  assert.notEqual(save.getAttribute('aria-disabled'), 'true');
  save.click();
  const box = await dialog('Save prompts/research.md?');
  assert.match(box.textContent, /The next Start research uses the new text\. No search reads this file/);
  assert.match(box.textContent, /\{date\} is not in the text, so run\.py research has nothing to fill in there\./);
  press(box, 'Save prompt');
  await tick(); await tick();
  assert.deepEqual(posted.map((p) => [p.path, p.body.path]), [['/api/prompt/save', 'prompts/research.md']]);
  // The judge's template must keep its placeholders: Save waits until they are back.
  entry('Judge: input template').click();
  area = find(container, (e) => e.tagName === 'TEXTAREA');
  area.value = '{instructions}\n{statement}\n';
  area.dispatch('input');
  assert.match(container.textContent, /The judge cannot use this text: it no longer contains \{solution\}/);
  assert.equal(buttonsOf(container).find((b) => b.textContent === 'Save').getAttribute('aria-disabled'), 'true');
  press(container, 'Discard');
  settingsView.dispose();
});
