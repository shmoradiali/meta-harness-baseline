// The figures of a round (static/figures.js) and the pages that show them: a round's expected performance (overall and per kind
// of problem) and expected cost (in dollars and in weighted tokens per problem) with its ratio to round 1's, the scoring
// reference's line (over the problems the run's rounds evaluated, as the rounds' own figures are) and a problem's figures in its
// row's tooltip, PARTIAL and LIMIT_PARTIAL (in the cells, on the call page and in the comparison of two rounds), the mean score of
// a problem's tries when they score part of the points, History's figures, and what the Problems page says of who reads the
// reference answers. The pages are driven with hand-written answers in the server's shapes: the run index of a search that runs
// one answer-* and one proof-* problem twice in each round (its summary and `set` hold mappings, one value per problem, as the
// shipped workflow's do), and scoring references in the schema of datasets/matharena/reference.json. What an older run or the
// demo lacks (no expected figures, no reference) leaves the pages as they were. The code search's rounds evaluate a program:
// their summary gives its speedup over round 1 (none in round 1, the base), its correct rate and its time per instance, and
// its cells a run's time (its CPU time; the time limit for a run that is not correct), wall-clock time and speedup; the tests
// of "a program's round" drive figures.js, the Rounds view, the drawer of one run (its result, the checker's verdict, the
// profile, its output and the instance's card), the Overview and History on answers in those shapes (the run index of a
// search that runs two instances twice in each round, as runner/program.py and the shipped workflow write it). The code
// search has no scoring reference. The last test is the money contract: a dollar
// figure is written by figures.js alone, and only from a cost_usd figure (a round's, the reference's, or in the Rounds view a
// run's and the mean of a problem's tries).
// Run it with `node ui/tests/js/figures.mjs` (test.mjs runs it with the other areas); ONLY=<part of a name> runs just those tests.

import assert from 'node:assert/strict';
import { readFileSync, readdirSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { find, dialogs } from './dom.mjs';
import { store } from '../../static/store.js';
import { fmt } from '../../static/ui.js';
import {
  usd, percentText, scoreText, performanceText, costText, costRatio, ratioText, firstName, expectedText, referenceLine, problemReference,
  evaluated, referenceOver, isProgram, programText, programParts, secondsText, speedupText, runsText, figuresTip, PROGRAM_TIP, EXPECTED_TIP,
} from '../../static/figures.js';
import { CATEGORY, PROGRAM_CATEGORIES, verdict, legend, openEvaluation } from '../../static/views/drawers.js';
import { VERDICTS, verdictKind, openCall } from '../../static/views/call.js';
import * as roundsPage from '../../static/views/rounds.js';
import * as overviewPage from '../../static/views/overview.js';
import * as historyPage from '../../static/views/history.js';
import * as problemsPage from '../../static/views/problems.js';

const STATIC = fileURLToPath(new URL('../../static/', import.meta.url));
const REPOSITORY = fileURLToPath(new URL('../../../', import.meta.url));
const FIXTURES = fileURLToPath(new URL('./fixtures/', import.meta.url));
const fixture = (name) => JSON.parse(readFileSync(FIXTURES + name, 'utf8'));

// ------------------------------------------------------------------ the answers
const LABEL = 'Another harness, its recorded runs on these problems';
const REFERENCE = {
  label: LABEL,
  source: 'the recorded runs',
  expected_performance: 0.87,
  performance_answer: 0.91,
  performance_proof: 0.83,
  expected_cost_usd: 0.938613,
  expected_cost: 469306,
  ci_performance: 0.046609,
  runs: 200,
  site: { expected_performance: 0.8396, expected_cost_usd: 0.7427, questions: 374, date: '2026-10-21', note: 'its site\'s figures over every competition' },
  per_problem: { 'answer-01': { score: 0, cost_usd: 1.171123, runs: 2 }, 'proof-52': { score: 0.666667, cost_usd: 1.392754, runs: 2 } },
  file: '../datasets/matharena/reference.json',
  flow: 'calibrate',
};
// A reference of four problems, two of which the run's rounds evaluate (answer-01 and proof-52): over all four it gives 50.0%
// at $0.40 a problem; over the run's two, 75.0% (answer 100.0%, proof 50.0%) at $0.45 (its rate: 500,000 weighted tokens a dollar).
const FOUR = {
  label: 'Earlier runs on four problems', expected_performance: 0.5, performance_answer: 0.5, performance_proof: 0.5, expected_cost_usd: 0.4,
  expected_cost: 200000, ci_performance: 0.1, runs: 8,
  per_problem: {
    'answer-01': { score: 1, cost_usd: 0.3, runs: 2 }, 'answer-02': { score: 0, cost_usd: 0.5, runs: 2 },
    'proof-52': { score: 0.5, cost_usd: 0.6, runs: 2 }, 'proof-53': { score: 0.5, cost_usd: 0.2, runs: 2 },
  },
};
const ALL_FOUR = ['answer-01', 'answer-02', 'proof-52', 'proof-53'];
const FOUR_WHOLE = '50.0% (answer 50.0%, proof 50.0%) · $0.40 per problem (200K weighted tokens)';
const FOUR_RUN = '75.0% (answer 100.0%, proof 50.0%) · $0.45 per problem (225K weighted tokens)';

// Round 1 ran the seed: answer-01 passed once and was rejected once (0.5), proof-52 earned 2 of 3 points once and passed once
// (0.833). Round 2: answer-01 passed twice (1); proof-52 earned 1 of 3 points from the ANSWER.md at its limit once, and its other
// run was discarded (in no average: 0.333).
const SUMMARY_1 = {
  problems: 2, runs: 4, discarded: 0, expected_performance: 0.667, performance_answer: 0.5, performance_proof: 0.833, expected_cost: 400000,
  expected_cost_usd: 0.8, cost_by_problem: { 'answer-01': 300000, 'proof-52': 500000 }, cost_valid_mean: 400000, solved: 2, pass: 2, partial: 1,
  reject: 1, limit_exceeded: 0, capped: 0, harness_failures: 0, measurement_uncertain: 0, tokens_weighted: 1600000, tokens_weighted_solved: 800000,
  seconds: 3600, calls: 4, memory_peak_mb_max: 512,
};
const SUMMARY_2 = {
  ...SUMMARY_1, discarded: 1, expected_performance: 0.667, performance_answer: 1, performance_proof: 0.333, expected_cost: 440000, expected_cost_usd: 0.88,
  cost_by_problem: { 'answer-01': 280000, 'proof-52': 600000 }, pass: 2, partial: 1, reject: 0, capped: 1, tokens_weighted: 1760000, seconds: 4000,
};
const INDEX_ROUNDS = [
  { round: 1, steps: { use_seed: '01/use_seed', harness: '01/harness', evaluation: '01/evaluation' }, summary: { evaluation: SUMMARY_1 },
    set: { seed_cost: { 'answer-01': 300000, 'proof-52': 500000 }, seed_cost_default: 400000 } },
  { round: 2, steps: { proposal: '02/proposal', harness: '02/harness', evaluation: '02/evaluation' }, summary: { evaluation: SUMMARY_2 }, set: {} },
];
const COLUMNS = ['category', 'score', 'cap', 'spent', 'tokens_weighted', 'measurement_valid'];
const cell = (round, id, category, score, spent) => ({
  folder: `0${round}/evaluation/problem_${id}`, category, score, cap: round === 1 ? 50000000 : 1500000, spent, tokens_weighted: spent, measurement_valid: true,
  base: id.replace(/-c[0-9]+$/, ''),
});
const ITEMS = {
  'answer-01-c1': { 1: cell(1, 'answer-01-c1', 'PASS', 1, 250000), 2: cell(2, 'answer-01-c1', 'PASS', 1, 260000) },
  'answer-01-c2': { 1: cell(1, 'answer-01-c2', 'REJECT', 0, 350000), 2: cell(2, 'answer-01-c2', 'PASS', 1, 300000) },
  'proof-52-c1': { 1: cell(1, 'proof-52-c1', 'PARTIAL', 2 / 3, 450000), 2: cell(2, 'proof-52-c1', 'LIMIT_PARTIAL', 1 / 3, 1600000) },
  'proof-52-c2': { 1: cell(1, 'proof-52-c2', 'PASS', 1, 550000), 2: cell(2, 'proof-52-c2', 'DISCARDED', 0, 90000) },
};
const ROUNDS = {
  flow: 'search', records: '/r/mh/main/run', rounds_folder: '/r/mh/main/run/rounds', written: '2026-10-21T12:00:00+02:00',
  state: { state: 'finished', round: 2, next: null }, rounds: INDEX_ROUNDS, tables: { evaluation: { columns: COLUMNS, as: 'problem', items: ITEMS } },
  other: {}, exists: true, live: null, reference: REFERENCE,
};
const PROBLEMS = {
  problems: [
    { id: 'answer-01', statement: 'Find the least n such that every graph on n vertices has the property.', first_line: 'Find the least n', answers: [] },
    { id: 'proof-52', statement: 'Prove that every tournament has a Hamiltonian path.', first_line: 'Prove that', answers: [] },
  ],
};
// History: /api/runs, each round's figures as the server's FIGURES gives them (a mapping in one of them is none there).
const figuresOf = (round, summary) => ({ round, ...Object.fromEntries(Object.entries(summary).map(([key, value]) => [key, typeof value === 'object' ? null : value])) });
const RUNS = {
  parent: '/r/mh/main', current: '/r/mh/main/run',
  runs: [
    { name: 'run', folder: '/r/mh/main/run', current: true, format: 2, state: 'finished', now: { state: 'finished' }, cancelled: null,
      created: '2026-10-21T10:00:00+02:00', last: '2026-10-21T12:00:00+02:00', after_round: 2, rounds: [figuresOf(1, SUMMARY_1), figuresOf(2, SUMMARY_2)],
      lock_pid: null, workflow: null },
    { name: 'tcs', folder: '/r/mh/main/tcs', current: false, format: 2, state: 'finished', now: { state: 'finished' }, cancelled: null,
      created: '2026-10-01T10:00:00+02:00', last: '2026-10-02T12:00:00+02:00', after_round: 1, rounds: [{ round: 1, problems: 20, solved: 10 }],
      lock_pid: null, workflow: null },
  ],
};

// ------------------------------------------------------------------ the server, the page's state, the tests
// An answer is a value, or a function of the request's query (URLSearchParams) that gives it.
let answers = {};
globalThis.fetch = async (url) => {
  const [path, query] = String(url).split('?');
  const found = Object.hasOwn(answers, path);
  const answer = found && typeof answers[path] === 'function' ? answers[path](new URLSearchParams(query || '')) : answers[path];
  return { ok: found, status: found ? 200 : 404, json: async () => (found ? structuredClone(answer) : { error: `No answer for ${path}.` }) };
};

// Every test starts from the finished search of the fixtures with this file's rounds, and the answers above.
function setup(changes = {}) {
  const finished = fixture('finished.json');
  const state = finished.state;
  state.run.rounds = structuredClone(INDEX_ROUNDS);
  state.run.handover = null;
  state.run.now = { ...state.run.now, round: 2 };
  state.run.after_round = 2;
  store.context = { path: '/r/mh/main/workflow.yaml', outline: null };
  store.run = state;
  store.plan = finished.plan;
  store.route = { name: 'rounds', params: {} };
  answers = { '/api/rounds': structuredClone(ROUNDS), '/api/problems': structuredClone(PROBLEMS), '/api/runs': structuredClone(RUNS), ...changes };
}

const settle = () => new Promise((resolve) => { setTimeout(resolve, 20); });
const by = (node, predicate) => find(node, predicate);
const withData = (key, value) => (element) => element.dataset && element.dataset[key] === value;

const tests = [];
const test = (name, run) => tests.push([name, run]);

// ------------------------------------------------------------------ figures.js
test('figures: dollars, percentages and scores', () => {
  assert.equal(usd(0.938613), '$0.94');
  assert.equal(usd(12.3), '$12.30');
  assert.equal(usd(0.042), '$0.042');
  assert.equal(usd(0), '$0.00');
  assert.equal(usd(-1.5), '-$1.50');
  for (const odd of [null, undefined, '0.5', {}, Number.NaN, Infinity]) assert.equal(usd(odd), '-');
  assert.equal(percentText(0.87), '87.0%');
  assert.equal(percentText(1), '100.0%');
  assert.equal(percentText(null), '-');
  assert.deepEqual([scoreText(2 / 3), scoreText(1), scoreText(0), scoreText(0.75), scoreText(undefined)], ['0.667', '1', '0', '0.75', '-']);
});

test('figures: a round\'s expected performance and cost, without what its summary does not give', () => {
  assert.equal(performanceText(REFERENCE), '87.0% (answer 91.0%, proof 83.0%)');
  assert.equal(performanceText({ expected_performance: 0.5 }), '50.0%');
  assert.equal(performanceText({ expected_performance: 0.5, performance_proof: 0.25, performance_answer: { 'answer-01': 1 } }), '50.0% (proof 25.0%)');
  assert.equal(costText(REFERENCE), '$0.94 per problem (469K weighted tokens)');
  assert.equal(costText({ expected_cost_usd: 0.8 }), '$0.80 per problem');
  assert.equal(costText({ expected_cost: 400000 }), '400K weighted tokens per problem');
  // An older run, the demo, another workflow file: no such figures, or mappings (one value per problem) in their place.
  for (const summary of [null, undefined, {}, SUMMARY_1.cost_by_problem, { problems: 4, solved: 2 }, { expected_performance: { a: 1 }, expected_cost: { a: 1 } },
    { expected_performance: '0.5', expected_cost_usd: '1' }]) {
    assert.equal(performanceText(summary), '', JSON.stringify(summary));
    assert.equal(costText(summary), '', JSON.stringify(summary));
    assert.equal(expectedText(summary, SUMMARY_1, 'seed'), '', JSON.stringify(summary));
  }
});

test('figures: the expected cost against round 1\'s', () => {
  assert.equal(costRatio(SUMMARY_2, SUMMARY_1), 1.1);
  assert.equal(ratioText(SUMMARY_2, SUMMARY_1, 'seed'), '1.10× seed');
  assert.equal(ratioText(SUMMARY_2, SUMMARY_1), '1.10× round 1');
  // Weighted tokens first; the dollars when one of the two has no weighted figure; none when round 1's is 0 or missing.
  assert.equal(costRatio({ expected_cost: 2, expected_cost_usd: 3 }, { expected_cost: 1, expected_cost_usd: 1 }), 2);
  assert.equal(costRatio({ expected_cost_usd: 1.2 }, { expected_cost: 5, expected_cost_usd: 0.8 }).toFixed(2), '1.50');
  for (const [figures, first] of [[SUMMARY_2, { expected_cost: 0 }], [SUMMARY_2, null], [{}, SUMMARY_1], [SUMMARY_2, { expected_cost: { a: 1 } }]]) {
    assert.equal(costRatio(figures, first), null);
    assert.equal(ratioText(figures, first, 'seed'), '');
  }
  assert.equal(firstName(INDEX_ROUNDS[0]), 'seed');
  assert.equal(firstName(INDEX_ROUNDS[1]), 'round 1');
  assert.equal(firstName(undefined), 'round 1');
  assert.equal(expectedText(SUMMARY_2, SUMMARY_1, 'seed'), '66.7% (answer 100.0%, proof 33.3%) · $0.88 per problem (440K weighted tokens) · 1.10× seed');
  assert.equal(expectedText(SUMMARY_1, null, 'seed'), '66.7% (answer 50.0%, proof 83.3%) · $0.80 per problem (400K weighted tokens)');
});

test('figures: the scoring reference\'s line, its tooltip, and a problem\'s figures', () => {
  const line = referenceLine(REFERENCE);
  assert.equal(line.textContent, `Reference · ${LABEL}: 87.0% (answer 91.0%, proof 83.0%) · $0.94 per problem (469K weighted tokens)`);
  const tip = line.dataset.tip;
  for (const words of ['200 runs; the expected performance ±4.7 points (95%).', 'its site\'s figures over every competition (374 questions, 2026-10-21): 84.0% · $0.74 per problem.',
    'From ../datasets/matharena/reference.json (the variable scoring_reference of the flow calibrate).']) assert.ok(tip.includes(words), tip);
  const unnamed = referenceLine({ ...REFERENCE, flow: null }).dataset.tip;
  assert.ok(unnamed.includes('From ../datasets/matharena/reference.json (the variable scoring_reference).'), unnamed);
  // No reference (the demo, another workflow file), or one without figures: no line.
  for (const none of [null, undefined, {}, { label: LABEL }, { label: LABEL, expected_performance: 'high' }, []]) assert.equal(referenceLine(none), null);
  assert.equal(referenceLine({ expected_cost_usd: 1.5 }).textContent, 'Reference · $1.50 per problem');
  assert.equal(problemReference(REFERENCE, 'proof-52'), `Reference (${LABEL}): mean score 0.667 and mean cost $1.39 over 2 runs.`);
  assert.equal(problemReference(REFERENCE, 'answer-01'), `Reference (${LABEL}): mean score 0 and mean cost $1.17 over 2 runs.`);
  assert.equal(problemReference({ per_problem: { p: { score: 1 } } }, 'p'), 'Reference: mean score 1.');
  for (const id of ['proof-99', 'constructor', '__proto__', 'toString']) assert.equal(problemReference(REFERENCE, id), '', id);
  for (const odd of [null, {}, { per_problem: [] }, { per_problem: { p: 'x' } }, { per_problem: { p: { runs: 2 } } }]) assert.equal(problemReference(odd, 'p'), '');
});

// The code search names no scoring reference (the matharena search's datasets/matharena/reference.json is not in this
// repository): its pages show no reference line and a problem's row no reference figures, as for any workflow without one.
test('figures: the shipped workflow names no scoring reference, and the pages show none', () => {
  const shipped = readFileSync(`${REPOSITORY}workflows/workflow.yaml`, 'utf8');
  assert.doesNotMatch(shipped, /^\s*scoring_reference:/m);
  for (const none of [null, undefined]) {
    assert.equal(referenceLine(none, { 1: ['bad-gor', 'planted-few'] }), null);
    assert.equal(problemReference(none, 'bad-gor'), '');
  }
});

test('figures: the problems each round evaluated, as its summary takes them', () => {
  assert.deepEqual(evaluated(ROUNDS), { 1: ['answer-01', 'proof-52'], 2: ['answer-01', 'proof-52'] });
  // A problem whose tries a round all discarded is in none of its averages (proof-52-c2 was discarded in round 2: c1 counts).
  const discarded = structuredClone(ROUNDS);
  discarded.tables.evaluation.items['proof-52-c1']['2'].category = 'DISCARDED';
  assert.deepEqual(evaluated(discarded), { 1: ['answer-01', 'proof-52'], 2: ['answer-01'] });
  // The round at work: its live cells, where a cell of the run index that has not finished gives way to its live one.
  const running = structuredClone(ROUNDS);
  running.tables.evaluation.items['answer-01-c1']['3'] = { state: 'not finished', folder: '03/evaluation/problem_answer-01-c1', base: 'answer-01' };
  running.live = { round: 3, step: 'evaluation', items: {
    'answer-01-c1': { state: 'scored', category: 'DISCARDED', base: 'answer-01' }, 'proof-53-c1': { state: 'queued', folder: null, base: 'proof-53' } } };
  assert.deepEqual(evaluated(running)[3], ['proof-53']);
  // The live cells of another for_each step are not the evaluation's.
  running.live.step = 'final_evaluation';
  assert.deepEqual(evaluated(running)[3], ['answer-01']);
  // The table of the step whose summary gives the figures, whatever the order of the tables; an item without a base is its own problem.
  const tables = structuredClone(ROUNDS);
  tables.tables = { warmup: { columns: ['category'], items: { other: { 1: { category: 'PASS' } } } }, ...tables.tables };
  tables.tables.evaluation.items['answer-03'] = { 2: { category: 'REJECT', score: 0 } };
  assert.deepEqual(evaluated(tables), { 1: ['answer-01', 'proof-52'], 2: ['answer-01', 'answer-03', 'proof-52'] });
  for (const nothing of [null, undefined, {}, { tables: [] }, { tables: { evaluation: { items: 'x' } } }, { live: { round: '1', items: { a: {} } } }]) {
    assert.deepEqual(evaluated(nothing), {}, JSON.stringify(nothing));
  }
});

test('figures: the reference over the problems of a run', () => {
  const over = referenceOver(FOUR, ['proof-52', 'answer-01']);
  assert.deepEqual([over.problems, over.missing, over.expected_performance, over.performance_answer, over.performance_proof], [2, [], 0.75, 1, 0.5]);
  assert.equal(expectedText(over), FOUR_RUN);
  // Over all its problems: its own figures again.
  assert.equal(expectedText(referenceOver(FOUR, ALL_FOUR)), FOUR_WHOLE);
  // A problem it has no figures for is left out and named; a kind of problem the run did not have has no figure.
  const some = referenceOver(FOUR, ['answer-01', 'answer-99', 'answer-01', 'constructor', '__proto__']);
  assert.deepEqual([some.problems, some.missing], [1, ['answer-99', 'constructor', '__proto__']]);
  assert.equal(expectedText(some), '100.0% (answer 100.0%) · $0.30 per problem (150K weighted tokens)');
  // What the reference has no figure for, it gives none of over the run either: a kind, the weighted tokens, a cost some problem lacks.
  const plain = { per_problem: { ...FOUR.per_problem, 'proof-53': { score: 0.5, runs: 2 } }, expected_performance: 0.5, performance_answer: 0.5 };
  assert.equal(expectedText(referenceOver(plain, ['answer-01', 'proof-52'])), '75.0% (answer 100.0%) · $0.45 per problem');
  assert.equal(expectedText(referenceOver(plain, ['answer-01', 'proof-53'])), '75.0% (answer 100.0%)');
  for (const [reference, ids] of [[FOUR, []], [FOUR, ['answer-99']], [FOUR, null], [{}, ['answer-01']], [null, ['answer-01']],
    [{ per_problem: { p: { score: '1', cost_usd: null } } }, ['p']], [{ per_problem: [] }, ['0']]]) {
    assert.equal(referenceOver(reference, ids), null, JSON.stringify([reference, ids]));
  }
});

test('figures: the reference\'s line over the problems the run evaluated', () => {
  const head = 'Reference · Earlier runs on four problems';
  // The run evaluated two of its four problems in every round: its figures over those two, and over all four in the tooltip.
  const line = referenceLine(FOUR, { 1: ['answer-01', 'proof-52'], 2: ['proof-52', 'answer-01'] });
  assert.equal(line.textContent, `${head}, on the 2 problems of this run: ${FOUR_RUN}`);
  for (const words of ['over the problems of this run it has figures for', `Over all its 4 problems: ${FOUR_WHOLE}.`, '8 runs; the expected performance ±10.0 points (95%).']) {
    assert.ok(line.dataset.tip.includes(words), line.dataset.tip);
  }
  // All of its problems, or none evaluated yet: its own figures, as before.
  for (const rounds of [{ 1: ALL_FOUR, 2: ALL_FOUR }, {}, null, undefined, { 1: [], 2: 'x' }]) {
    const own = referenceLine(FOUR, rounds);
    assert.equal(own.textContent, `${head}: ${FOUR_WHOLE}`, JSON.stringify(rounds));
    assert.ok(!own.dataset.tip.includes('Over all its'), own.dataset.tip);
  }
  // A problem of the run it has no figures for: left out, and said so.
  const missing = referenceLine(FOUR, { 1: ['answer-01', 'answer-77', 'proof-52'] });
  assert.equal(missing.textContent, `${head}, on 2 of the 3 problems of this run (it has no figures for the other): ${FOUR_RUN}`);
  assert.ok(missing.dataset.tip.includes('It has no figures for answer-77: the line leaves it out.'), missing.dataset.tip);
  const many = referenceLine(FOUR, { 1: ['answer-01', 'x-1', 'x-2', 'x-3'] });
  assert.ok(many.textContent.startsWith(`${head}, on 1 of the 4 problems of this run (it has no figures for the other 3): 100.0%`), many.textContent);
  assert.ok(many.dataset.tip.includes('It has no figures for x-1, x-2 and x-3: the line leaves them out.'), many.dataset.tip);
  // None of the run's problems: no figure on the line, its own in the tooltip.
  const none = referenceLine(FOUR, { 1: ['p1', 'p2'] });
  assert.equal(none.textContent, `${head}: no figures for any of the 2 problems of this run`);
  assert.ok(none.dataset.tip.includes(`Over all its 4 problems: ${FOUR_WHOLE}.`), none.dataset.tip);
  assert.equal(referenceLine(FOUR, { 3: ['p1'] }).textContent, `${head}: no figures for the problem of this run`);
  // A round that had fewer of the run's problems: named on the line, its own figures in the tooltip.
  const fewer = referenceLine(FOUR, { 1: ['answer-01', 'proof-52'], 2: ['answer-01'] });
  assert.equal(fewer.textContent, `${head}, on the 2 problems of this run (round 2 had 1 of them): ${FOUR_RUN}`);
  assert.ok(fewer.dataset.tip.includes('Round 2 had 1 of them: 100.0% (answer 100.0%) · $0.30 per problem (150K weighted tokens).'), fewer.dataset.tip);
  const whole = referenceLine(FOUR, { 1: [...ALL_FOUR, 'p9'], 2: ['answer-01', 'answer-02', 'proof-53'], 10: ['answer-01', 'p9'] });
  assert.ok(whole.textContent.startsWith(`${head}, on 4 of the 5 problems of this run (it has no figures for the other; rounds 2 and 10 had fewer): `), whole.textContent);
  assert.ok(whole.dataset.tip.includes('Round 10 had 2 of them (1 with figures): 100.0% (answer 100.0%)'), whole.dataset.tip);
  assert.equal(referenceLine(FOUR, { 1: ALL_FOUR, 2: ['answer-01', 'answer-02', 'proof-53'] }).textContent,
    `${head}, on the 4 problems of this run (round 2 had 3 of them): ${FOUR_WHOLE}`);
  // A reference without figures per problem gives its own, and says so; one without a label starts with the problems.
  assert.equal(referenceLine({ label: 'L', expected_performance: 0.5 }, { 1: ['a'] }).textContent, 'Reference · L, over all its problems (it has no figures per problem): 50.0%');
  assert.equal(referenceLine({ per_problem: FOUR.per_problem }, { 1: ['answer-01'] }).textContent, 'Reference · on the 1 problem of this run: 100.0% · $0.30 per problem');
  assert.equal(referenceLine({ per_problem: FOUR.per_problem }, { 1: ['p1'] }), null);
  assert.equal(referenceLine({ label: 'L' }, { 1: ['answer-01'] }), null);
});

// ------------------------------------------------------------------ the categories and the figures of a cell
test('categories: PARTIAL and LIMIT_PARTIAL, in the legend\'s order', () => {
  const names = Object.keys(CATEGORY);
  assert.ok(names.indexOf('PASS_WITH_FIX') < names.indexOf('PARTIAL') && names.indexOf('PARTIAL') < names.indexOf('REJECT'), names.join());
  assert.ok(names.indexOf('LIMIT_PASS_WITH_FIX') < names.indexOf('LIMIT_PARTIAL') && names.indexOf('LIMIT_PARTIAL') < names.indexOf('LIMIT_REJECT'), names.join());
  assert.deepEqual(verdict({ state: 'scored', category: 'PARTIAL', score: 2 / 3 }), { cls: 'mixed', glyph: '◐', label: 'Part of the points', score: 2 / 3 });
  assert.equal(verdict({ state: 'scored', category: 'LIMIT_PARTIAL' }).label, 'Part of the points (ANSWER.md at the limit)');
  const words = legend().textContent;
  assert.ok(words.includes('Part of the points') && words.includes('Part of the points (ANSWER.md at the limit)'), words);
});

test('calls: every category has its words, PARTIAL a badge that is not a pass\'s, and a judge\'s score its decimals', async () => {
  for (const name of Object.keys(CATEGORY)) assert.ok(Object.hasOwn(VERDICTS, name), name);
  assert.deepEqual([VERDICTS.PARTIAL, VERDICTS.LIMIT_PARTIAL], ['Part of the points', 'Part of the points (ANSWER.md at the limit)']);
  assert.deepEqual(['PASS', 'PASS_WITH_FIX', 'LIMIT_PASS', 'LIMIT_PASS_WITH_FIX'].map(verdictKind), ['good', 'good', 'good', 'good']);
  assert.deepEqual(['REJECT', 'LIMIT_REJECT', 'HARNESS_FAILURE', 'LIMIT_EXCEEDED'].map(verdictKind), ['warn', 'warn', 'warn', 'warn']);
  assert.deepEqual(['PARTIAL', 'LIMIT_PARTIAL', 'DISCARDED', 'PASSABLE', '', undefined].map(verdictKind), ['', '', '', '', '', '']);
  // A judge call of a proof that earned 2 of its 3 points: its badge and its score.
  const record = { id: 'run:private/rounds/01/evaluation/problem_proof-52-c1/judge-001/call-001', kind: 'ask', model_name: 'judge', step: 'evaluation.judge',
    status: 'ok', verdict: 'PARTIAL', model: 'claude-opus-5-5', round: 1, problem: 'proof-52', attempt: 1, path: '/r/mh/main/run/private/rounds/01/evaluation/problem_proof-52-c1/judge-001/call-001' };
  const judge = { category: 'PARTIAL', score: 2 / 3, verdict: 'pass', edits: 'none', bugs: 'A step is not justified.', attempts: 1, failed_attempts: [],
    folder: '/r/mh/main/run/private/rounds/01/evaluation/problem_proof-52-c1/judge-001', verdict_file: null, answer: null, error: null };
  setup({ '/api/call': { record, judge, files: [], prompt: 'Grade this proof.', response: '{}' } });
  const closed = openCall(record.id);
  await settle();
  const [panel] = dialogs();
  try {
    const mark = by(panel, (element) => element.tagName === 'SPAN' && (element.attributes.class || '').startsWith('badge') && element.textContent === 'Part of the points');
    assert.ok(mark && !mark.attributes.class.includes('good'), mark && mark.attributes.class);
    by(panel, withData('focus', 'tab-settings')).click();
    assert.ok(panel.textContent.includes('VerdictPart of the pointsGiven byattempt 1 (this call)Score0.667'), panel.textContent);
  } finally {
    panel.close();
    await closed;
  }
});

test('fmt.figure: a fraction with three decimals, a mapping by its size, the rest as before', () => {
  assert.equal(fmt.figure('score', 2 / 3), '0.667');
  assert.equal(fmt.figure('score', 1), '1');
  assert.equal(fmt.figure('score', 0.5), '0.5');
  assert.equal(fmt.figure('cap', 1500000), '1.5M');
  assert.equal(fmt.figure('spent', 12345.678), '12.3K');
  assert.equal(fmt.figure('cost_by_problem', { 'answer-01': 1, 'proof-52': 2 }), '2 values');
  assert.equal(fmt.figure('files', ['a', 'b']), 'a,b');
  assert.equal(fmt.figure('measurement_valid', true), 'true');
  assert.equal(fmt.figure('tokens_weighted', 2500000), '2.5M');
  assert.equal(fmt.figure('seconds', 90), '1m 30s');
});

// ------------------------------------------------------------------ the pages
test('rounds: the heads, the reference, and the mean score of tries that score part of the points', async () => {
  setup();
  const page = document.createElement('div');
  try {
    await roundsPage.render(page);
    const heads = page.querySelectorAll('th').filter((element) => (element.attributes.class || '').includes('round-head'));
    assert.equal(heads.length, 2);
    assert.ok(heads[0].textContent.includes('66.7% (answer 50.0%, proof 83.3%)$0.80 per problem (400K weighted tokens)2/2 · 1.6M · 1h 00m'), heads[0].textContent);
    assert.ok(!heads[0].textContent.includes('×'), 'round 1 is not compared with itself');
    assert.ok(heads[1].textContent.includes('66.7% (answer 100.0%, proof 33.3%)$0.88 per problem (440K weighted tokens) · 1.10× seed'), heads[1].textContent);
    assert.ok(by(heads[1], (element) => element.dataset && /^Expected performance: /.test(element.dataset.tip || '')), 'the figures say what they are');
    const line = by(page, (element) => element.tagName === 'P' && element.textContent.startsWith('Reference · '));
    assert.equal(line.textContent, `Reference · ${LABEL}: 87.0% (answer 91.0%, proof 83.0%) · $0.94 per problem (469K weighted tokens)`);
    // proof-52's tries score part of the points: its cells give their mean score (the discarded try in no average).
    const proof = by(page, withData('problem', 'proof-52'));
    const cells = proof.querySelectorAll('button').filter((element) => (element.attributes.class || '').includes('cell group'));
    assert.deepEqual(cells.map((element) => element.querySelector('span').textContent), ['◐mean score 0.833', '◐mean score 0.333']);
    assert.ok(cells.every((element) => element.attributes.class.includes('s-mixed')), cells.map((element) => element.attributes.class).join());
    assert.ok(cells[0].dataset.tip.startsWith('proof-52 in round 1: 2 tries, 1 passed, mean score 0.833.'), cells[0].dataset.tip);
    // answer-01's are passed or not: how many passed, as before.
    const answer = by(page, withData('problem', 'answer-01'));
    const counts = answer.querySelectorAll('button').filter((element) => (element.attributes.class || '').includes('cell group'));
    assert.deepEqual(counts.map((element) => element.querySelector('span').textContent), ['◐1/2 passed', '✓2/2 passed']);
    // The problem's name: what the reference says of it, then its statement.
    const name = by(proof, (element) => element.tagName === 'TH');
    assert.equal(name.dataset.tip, `Reference (${LABEL}): mean score 0.667 and mean cost $1.39 over 2 runs. Prove that every tournament has a Hamiltonian path.`);
    // A try's own cell: its verdict and its score with three decimals, then its time and cost (here the run index's weighted
    // tokens: these cells give no dollars); the index's other columns in its tooltip.
    proof.querySelector('button').click();
    const tryRow = by(page, withData('item', 'proof-52-c1'));
    assert.ok(tryRow.textContent.includes('Part of the points0.667450K tokens'), tryRow.textContent);
    assert.ok(tryRow.textContent.includes('Part of the points (ANSWER.md at the limit)0.3331.6M tokens'), tryRow.textContent);
    const tryCell = by(tryRow, withData('focus', 'cell-1-proof-52-c1'));
    assert.ok(tryCell.dataset.tip.endsWith('Cost 450K weighted tokens. Run index: score 0.667, cap 50M, spent 450K, tokens_weighted 450K, measurement_valid true.'), tryCell.dataset.tip);
    assert.ok(by(page, (element) => element.tagName === 'DETAILS' && element.textContent.includes('some of a problem\'s tries passed or scored part of the points')));
  } finally {
    roundsPage.dispose();
  }
});

test('rounds: the reference\'s line is over the problems the rounds evaluated', async () => {
  setup({ '/api/rounds': { ...structuredClone(ROUNDS), reference: FOUR } });
  const page = document.createElement('div');
  try {
    await roundsPage.render(page);
    const line = by(page, (element) => element.tagName === 'P' && element.textContent.startsWith('Reference · '));
    assert.equal(line.textContent, `Reference · ${FOUR.label}, on the 2 problems of this run: ${FOUR_RUN}`);
    assert.ok(line.dataset.tip.includes(`Over all its 4 problems: ${FOUR_WHOLE}.`), line.dataset.tip);
  } finally {
    roundsPage.dispose();
  }
});

test('rounds: comparing two rounds of a try gives the score of each', async () => {
  const evaluation = (query) => {
    const round = query.get('dir').includes('/01/') ? 1 : 2;
    return { result: { category: round === 1 ? 'PARTIAL' : 'LIMIT_PARTIAL', score: round === 1 ? 2 / 3 : 1 / 3, seconds: 600, calls: 3 },
      verdict: { verdict: 'pass', edits: 'none', bugs: '' }, tokens: { weighted: round === 1 ? 450000 : 1600000 }, solution: 'The proof.' };
  };
  setup({ '/api/evaluation': evaluation });
  const page = document.createElement('div');
  try {
    await roundsPage.render(page);
    // Every try shown (the page keeps which problems show theirs), then the comparison on: a try's cell in round 1, then in round 2.
    for (const id of ['everyTry', 'compareRounds']) {
      const box = by(page, (element) => element.tagName === 'INPUT' && element.attributes.id === id);
      box.checked = true;
      box.dispatch('change');
    }
    by(page, withData('focus', 'cell-1-proof-52-c1')).click();
    by(page, withData('focus', 'cell-2-proof-52-c1')).click();
    await settle();
    const [panel] = dialogs();
    assert.ok(panel, 'the comparison is open');
    const text = panel.textContent;
    assert.ok(text.includes('Round 1◐Part of the pointsScore0.667Weighted tokens450K'), text);
    assert.ok(text.includes('Round 2◐Part of the points (ANSWER.md at the limit)Score0.333Weighted tokens1.6M'), text);
    panel.close();
    // The page keeps both switches for its next showing: off again, as the other tests expect it.
    for (const id of ['compareRounds', 'everyTry']) {
      const box = by(page, (element) => element.tagName === 'INPUT' && element.attributes.id === id);
      box.checked = false;
      box.dispatch('change');
    }
  } finally {
    roundsPage.dispose();
  }
});

test('rounds: an older run without expected figures, and no reference, read as before', async () => {
  const old = structuredClone(ROUNDS);
  delete old.reference;
  for (const entry of old.rounds) entry.summary.evaluation = { problems: 2, solved: 1, tokens_weighted: 1600000, seconds: 3600, pass: 1, reject: 1 };
  for (const cells of Object.values(old.tables.evaluation.items)) {
    for (const item of Object.values(cells)) {
      delete item.score;
      if (item.category === 'PARTIAL' || item.category === 'LIMIT_PARTIAL' || item.category === 'DISCARDED') item.category = 'REJECT';
    }
  }
  setup({ '/api/rounds': old });
  const page = document.createElement('div');
  try {
    await roundsPage.render(page);
    const text = page.textContent;
    assert.ok(!text.includes('Reference · ') && !text.includes('%') && !text.includes('$'), text);
    const heads = page.querySelectorAll('th').filter((element) => (element.attributes.class || '').includes('round-head'));
    assert.ok(heads[1].textContent.startsWith('round 21/2 · 1.6M · 1h 00m'), heads[1].textContent);
    const proof = by(page, withData('problem', 'proof-52'));
    const cells = proof.querySelectorAll('button').filter((element) => (element.attributes.class || '').includes('cell group'));
    assert.deepEqual(cells.map((element) => element.querySelector('span').textContent), ['◐1/2 passed', '✗0/2 passed']);
    assert.equal(by(proof, (element) => element.tagName === 'TH').dataset.tip, 'Prove that every tournament has a Hamiltonian path.');
  } finally {
    roundsPage.dispose();
  }
});

test('overview: the rounds strip under the reference line', async () => {
  setup();
  const page = document.createElement('div');
  try {
    await overviewPage.render(page, {});
    await settle();
    const strip = by(page, (element) => (element.attributes.class || '').split(' ').includes('round-row') && element.dataset.focus === 'round-1').parentNode;
    assert.equal(strip.children[0].textContent, `Reference · ${LABEL}: 87.0% (answer 91.0%, proof 83.0%) · $0.94 per problem (469K weighted tokens)`);
    const [first, second] = strip.children.slice(1, 3);
    assert.ok(first.textContent.includes('66.7% (answer 50.0%, proof 83.3%) · $0.80 per problem (400K weighted tokens) · 2/2 solved · 1h 00m'), first.textContent);
    assert.ok(second.textContent.includes('66.7% (answer 100.0%, proof 33.3%) · $0.88 per problem (440K weighted tokens) · 1.10× seed · 2/2 solved · 1h 06m'), second.textContent);
    assert.ok(second.dataset.tip.includes('Expected performance: '), second.dataset.tip);
    // Without a reference and without the figures (an older run, the demo), the strip says what it said.
    overviewPage.dispose();
    setup({ '/api/rounds': { ...structuredClone(ROUNDS), reference: null } });
    for (const entry of store.run.run.rounds) entry.summary.evaluation = { problems: 2, solved: 1, tokens_weighted: 1600000, tokens_weighted_solved: 800000, seconds: 3600 };
    const plain = document.createElement('div');
    await overviewPage.render(plain, {});
    await settle();
    const row = by(plain, (element) => element.dataset && element.dataset.focus === 'round-2');
    assert.ok(row.textContent.includes('1/2 solved · 1.6M weighted tokens (800K on solved) · 1h 00m'), row.textContent);
    assert.ok(!plain.textContent.includes('Reference · '), 'no reference line');
  } finally {
    overviewPage.dispose();
  }
});

test('overview: the reference\'s line is over the problems the rounds evaluated', async () => {
  setup({ '/api/rounds': { ...structuredClone(ROUNDS), reference: FOUR } });
  const page = document.createElement('div');
  try {
    await overviewPage.render(page, {});
    await settle();
    const strip = by(page, (element) => (element.attributes.class || '').split(' ').includes('round-row') && element.dataset.focus === 'round-1').parentNode;
    assert.equal(strip.children[0].textContent, `Reference · ${FOUR.label}, on the 2 problems of this run: ${FOUR_RUN}`);
    assert.ok(strip.children[0].dataset.tip.includes(`Over all its 4 problems: ${FOUR_WHOLE}.`), strip.children[0].dataset.tip);
  } finally {
    overviewPage.dispose();
  }
});

test('history: each round\'s expected performance and cost, else what it solved', async () => {
  setup();
  const page = document.createElement('div');
  try {
    await historyPage.render(page);
    const rows = page.querySelectorAll('tr');
    assert.deepEqual(rows[0].children.map((element) => element.textContent), ['Run', 'State', 'Created', 'Last activity', 'Rounds', 'Per round', 'Instances', '']);
    const cell = rows[1].children[5];
    assert.equal(cell.textContent, 'R1 66.7% ($0.80) · R2 66.7% ($0.88)');
    assert.equal(cell.dataset.tip, 'Round 1: 66.7% (answer 50.0%, proof 83.3%) · $0.80 per problem (400K weighted tokens). '
      + 'Round 2: 66.7% (answer 100.0%, proof 33.3%) · $0.88 per problem (440K weighted tokens) · 1.10× round 1.');
    assert.equal(rows[2].children[5].textContent, 'R1 10/20');
    assert.equal(rows[2].children[5].dataset.tip, undefined);
    historyPage.dispose();
    // A runs folder of older runs only: the column says what it always said.
    setup({ '/api/runs': { ...structuredClone(RUNS), runs: [structuredClone(RUNS.runs[1])] } });
    const old = document.createElement('div');
    await historyPage.render(old);
    assert.equal(old.querySelectorAll('tr')[0].children[5].textContent, 'Solved per round');
  } finally {
    historyPage.dispose();
  }
});

test('problems: a problem\'s row carries the reference\'s figures for it', async () => {
  const listed = fixture('problems.json');
  const [first, second] = listed.problems.problems;
  const reference = { label: LABEL, expected_performance: 0.5, per_problem: { [first.id]: { score: 0.5, cost_usd: 0.25, runs: 2 } } };
  setup({ '/api/problems': { ...listed.problems, reference }, '/api/problem': listed.problem });
  const page = document.createElement('div');
  try {
    await problemsPage.render(page, {});
    const row = (id) => by(page, (element) => element.tagName === 'TR' && element.children[0] && element.children[0].textContent.startsWith(id));
    assert.equal(row(first.id).dataset.tip, `Show ${first.id}: its statement and its answer files. Reference (${LABEL}): mean score 0.5 and mean cost $0.25 over 2 runs.`);
    assert.equal(row(second.id).dataset.tip, `Show ${second.id}: its statement and its answer files.`);
  } finally {
    problemsPage.dispose();
  }
});

// Who reads the reference answers is the workflow file's to say, so no sentence of the page may say that only the proposer
// reads them, or that a step never sees them.
test('problems: who reads the reference answers is up to the workflow file', async () => {
  const listed = fixture('problems.json');
  const [first] = listed.problems.problems;
  const answer = { path: `${first.id}.md`, size: 12, editable: true, text: 'The answer.', sha256: 'a'.repeat(64), note: null };
  const run = { path: '/r/mh/main/runs/search', live: false, changes: [] };
  setup({ '/api/problems': { ...listed.problems, run }, '/api/problem': { ...listed.problem, answers: [answer] } });
  const wrong = /only the proposer|proposer reads|never see|next session/i;
  const page = document.createElement('div');
  try {
    await problemsPage.render(page, { file: first.file });
    await settle();
    const text = page.textContent;
    assert.doesNotMatch(text, wrong);
    assert.ok(text.includes('Who reads which of these files is up to the workflow file. Nothing on this page calls a model.'), text);
    assert.ok(text.includes('Reference answers may change at any time: a step that reads them takes them as they are when it runs.'), text);
    assert.ok(text.includes('Who reads these is up to the workflow file. '), text);
    // Deleting an answer: the dialog says the same.
    by(page, (element) => element.tagName === 'BUTTON' && element.dataset.tip === `Delete ${answer.path} from the answers folder.`).click();
    const [confirm] = dialogs();
    assert.doesNotMatch(confirm.textContent, wrong);
    assert.ok(confirm.textContent.includes('a step that reads the answers takes them as they are when it runs.'), confirm.textContent);
    by(confirm, (element) => element.tagName === 'BUTTON' && element.textContent === 'Cancel').click();
    await settle();
    // The form that edits an answer.
    by(page, (element) => element.tagName === 'BUTTON' && element.dataset.tip === `Edit ${answer.path}.`).click();
    const form = page.textContent;
    assert.doesNotMatch(form, wrong);
    assert.ok(form.includes('Who reads it is up to the workflow file.'), form);
    assert.ok(form.includes('The run in the records folder goes on with the new text: a step that reads the answers takes them as they are when it runs.'), form);
    problemsPage.dispose();
    // An empty problem folder: its introduction.
    setup({ '/api/problems': { ...listed.problems, problems: [] } });
    const empty = document.createElement('div');
    await problemsPage.render(empty, {});
    assert.doesNotMatch(empty.textContent, wrong);
    assert.ok(empty.textContent.includes('Who reads them is up to the workflow file, and they may change between rounds.'), empty.textContent);
  } finally {
    problemsPage.dispose();
  }
});

// ------------------------------------------------------------------ a program's round (the code search)
// Round 1 ran the seed on two instances, twice each: every run correct (the speedups' base). Round 2 ran the proposer's
// program: bad-gor's runs 1.25 and 1.0 times as fast as the seed's mean, planted-few's first run wrong (counted at the 60 s
// time limit), its second 1.2 times as fast.
const PROGRAM_1 = {
  problems: 2, runs: 4, speedup: null, correct_rate: 1, expected_seconds: 0.531, expected_wall_seconds: 0.61, seconds_total: 2.12, solved: 2, pass: 4, wrong: 0,
  limit_exceeded: 0, crashes: 0, cpu_rule: 0, build_failures: 0, seconds_by_problem: { 'bad-gor': 0.4, 'planted-few': 0.66 }, speedup_by_problem: {}, max_rss_mb_max: 51,
};
const PROGRAM_2 = {
  ...PROGRAM_1, speedup: 1.2345, correct_rate: 0.75, expected_seconds: 0.43, expected_wall_seconds: 0.5, seconds_total: 61.27, pass: 3, wrong: 1,
  seconds_by_problem: { 'bad-gor': 0.36, 'planted-few': 30.275 }, speedup_by_problem: { 'bad-gor': 1.118, 'planted-few': 0.115 },
};
const run = (round, id, category, seconds, speedup, wall) => ({
  folder: `0${round}/evaluation/problem_${id}`, sha256: 'a'.repeat(64), category, score: category === 'PASS' ? 1 : 0, seconds, wall_seconds: wall, speedup,
  base: id.replace(/-c[0-9]+$/, ''),
});
const PROGRAM_ROUNDS = {
  flow: 'search', records: '/r/mhc/run', rounds_folder: '/r/mhc/run/rounds', written: '2026-10-30T18:00:00+01:00', state: { state: 'finished', round: 2, next: null },
  rounds: [
    { round: 1, steps: { use_seed: '01/use_seed', harness: '01/harness', build: '01/build', evaluation: '01/evaluation' }, summary: { evaluation: PROGRAM_1 },
      set: { seed_seconds: PROGRAM_1.seconds_by_problem } },
    { round: 2, steps: { proposal: '02/proposal', harness: '02/harness', build: '02/build', evaluation: '02/evaluation' }, summary: { evaluation: PROGRAM_2 },
      set: { seed_seconds: PROGRAM_1.seconds_by_problem } },
  ],
  tables: { evaluation: { columns: ['category', 'score', 'seconds', 'wall_seconds', 'speedup'], as: 'problem', items: {
    'bad-gor-c1': { 1: run(1, 'bad-gor-c1', 'PASS', 0.4, null, 0.45), 2: run(2, 'bad-gor-c1', 'PASS', 0.32, 1.25, 0.36) },
    'bad-gor-c2': { 1: run(1, 'bad-gor-c2', 'PASS', 0.4, null, 0.44), 2: run(2, 'bad-gor-c2', 'PASS', 0.4, 1, 0.41) },
    'planted-few-c1': { 1: run(1, 'planted-few-c1', 'PASS', 0.66, null, 0.7), 2: run(2, 'planted-few-c1', 'WRONG', 60, 0.011, 0.5) },
    'planted-few-c2': { 1: run(1, 'planted-few-c2', 'PASS', 0.66, null, 0.72), 2: run(2, 'planted-few-c2', 'PASS', 0.55, 1.2, 0.6) },
  } } },
  other: { build: { 1: { status: 'ok', seconds: 1.9 }, 2: { status: 'ok', seconds: 1.6 } } }, exists: true, live: null, reference: null,
};
const heads = (page) => page.querySelectorAll('th').filter((element) => (element.attributes.class || '').includes('round-head'));
const groupCells = (row) => row.querySelectorAll('button').filter((element) => (element.attributes.class || '').includes('cell group'));

test('figures: a program\'s round in one line, round 1 the speedups\' base, and what its figures are', () => {
  assert.ok(isProgram(PROGRAM_1) && isProgram(PROGRAM_2) && isProgram({ correct_rate: 0 }) && isProgram({ speedup: 2 }));
  for (const other of [null, undefined, {}, SUMMARY_1, { speedup: null }, { correct_rate: '1' }, { expected_seconds: { a: 1 } }]) assert.ok(!isProgram(other), JSON.stringify(other));
  assert.equal(programText(PROGRAM_2, PROGRAM_1, 'seed'), 'speedup 1.23× seed · 75.0% correct · 0.43 s per instance');
  assert.equal(expectedText(PROGRAM_2, PROGRAM_1, 'seed'), 'speedup 1.23× seed · 75.0% correct · 0.43 s per instance');
  // Round 1 (no `first`) is the base of the speedups: the seed's when it copied the seed, else round 1's.
  assert.equal(expectedText(PROGRAM_1, null, 'seed'), 'seed: the speedups\' base · 100.0% correct · 0.531 s per instance');
  assert.equal(expectedText(PROGRAM_1, null), 'round 1: the speedups\' base · 100.0% correct · 0.531 s per instance');
  assert.deepEqual(programParts(PROGRAM_2, true, 'seed'), ['speedup 1.23× seed', '75.0% correct', '0.43 s per instance']);
  // A later round without a speedup, and a round without a correct run.
  assert.equal(programText({ correct_rate: 0.5, expected_seconds: 2 }, PROGRAM_1, 'seed'), '50.0% correct · 2 s per instance');
  assert.equal(programText({ correct_rate: 0, speedup: 0.004, expected_seconds: null }, PROGRAM_1, 'seed'), 'speedup 0.00× seed · 0.0% correct · no correct run');
  assert.equal(programText(SUMMARY_2, SUMMARY_1, 'seed'), '');
  assert.deepEqual([0.531, 0.53, 12.345, 0.0004, 300, null, '1'].map(secondsText), ['0.531 s', '0.53 s', '12.3 s', '0.0004 s', '5m 00s', '-', '-']);
  assert.deepEqual([1.2345, 0.011, 140.4, null, '2'].map(speedupText), ['1.23×', '0.01×', '140×', '-', '-']);
  assert.equal(runsText(PROGRAM_2), '4 runs: 3 passed, 1 wrong');
  assert.equal(runsText({ runs: 6, pass: 2, limit_exceeded: 1, crashes: 1, cpu_rule: 1, build_failures: 1 }),
    '6 runs: 2 passed, 1 over the time limit, 1 crashed, 1 broke the CPU rule, 1 not built');
  assert.equal(runsText({ runs: 1, pass: 0 }), '1 run');
  assert.equal(runsText(SUMMARY_1), '4 runs: 2 passed');
  assert.equal(runsText({}), '');
  // The tooltip: what the figures are (the time is the CPU time), and the wall-clock time per instance when the summary gives it.
  assert.ok(PROGRAM_TIP.startsWith('Speedup: the geometric mean over the instances') && PROGRAM_TIP.includes('its CPU time (user and system, of all its processes)'), PROGRAM_TIP);
  assert.equal(figuresTip(PROGRAM_2), `${PROGRAM_TIP} Wall clock: 0.5 s per instance (the same mean of the runs' wall-clock time).`);
  assert.equal(figuresTip({ ...PROGRAM_2, expected_wall_seconds: null }), PROGRAM_TIP);
  assert.equal(figuresTip(SUMMARY_1), EXPECTED_TIP);
  // A program's categories: each has a glyph, a label that does not rely on colour and its words; the failures do not look like a pass.
  for (const name of PROGRAM_CATEGORIES) {
    assert.ok(Object.hasOwn(CATEGORY, name) && Object.hasOwn(VERDICTS, name), name);
    if (name !== 'PASS') assert.notEqual(verdict({ state: 'scored', category: name }).cls, 'pass', name);
  }
  assert.deepEqual(['WRONG', 'CRASH', 'CPU_RULE', 'BUILD_FAILURE'].map(verdictKind), ['warn', 'warn', 'warn', 'warn']);
  assert.equal(verdict({ state: 'running' }).label, 'Running (the timed run)');
  assert.equal(verdict({ state: 'profiling' }).label, 'Profiling');
});

test('rounds: a program\'s rounds: the heads, each run\'s time and speedup, an instance\'s mean, the legend', async () => {
  setup({ '/api/rounds': structuredClone(PROGRAM_ROUNDS), '/api/problems': { problems: [] } });
  const page = document.createElement('div');
  try {
    await roundsPage.render(page);
    const [first, second] = heads(page);
    assert.ok(first.textContent.startsWith('round 1· seedseed: the speedups\' base100.0% correct · 0.531 s per instance2/2 · 4 runs: 4 passed'), first.textContent);
    assert.ok(second.textContent.startsWith('round 2speedup 1.23× seed75.0% correct · 0.43 s per instance2/2 · 4 runs: 3 passed, 1 wrong'), second.textContent);
    // No token or cost figure where the summary gives none.
    for (const head of [first, second]) assert.ok(!/ · -|weighted|NaN/.test(head.textContent), head.textContent);
    assert.ok(by(second, (element) => element.dataset && (element.dataset.tip || '').startsWith('Speedup: ')), 'the figures say what they are');
    assert.ok(by(second, (element) => element.tagName === 'BUTTON' && element.textContent === 'program'), 'a button opens the round\'s program');
    // A program's runs call no model: the head breaks the round's running time down instead of its tokens.
    assert.ok(by(second, (element) => element.tagName === 'BUTTON' && element.textContent === 'time'), 'a button opens the round\'s running time');
    assert.ok(!by(second, (element) => element.tagName === 'BUTTON' && element.textContent === 'tokens'), 'no tokens button on a program\'s round');
    // An instance's cells: how many runs passed, then the mean time of its runs and the geometric mean of their speedups.
    const bad = groupCells(by(page, withData('problem', 'bad-gor')));
    assert.deepEqual(bad.map((element) => element.querySelector('span').textContent), ['✓2/2 passed', '✓2/2 passed']);
    assert.deepEqual(bad.map((element) => (element.textContent.match(/mean .*$/) || [])[0]), ['mean 0.4 s', 'mean 0.36 s · 1.12×']);
    assert.ok(bad[1].dataset.tip.includes('Mean of its finished runs: time 0.36 s, speedup 1.12× (their geometric mean), wall clock 0.385 s.'), bad[1].dataset.tip);
    const planted = groupCells(by(page, withData('problem', 'planted-few')));
    assert.ok(planted[1].attributes.class.includes('s-mixed') && planted[1].textContent.startsWith('◐1/2 passed'), planted[1].textContent);
    assert.ok(planted[1].textContent.includes('mean 30.3 s · 0.11×'), planted[1].textContent);
    assert.ok(planted[1].dataset.tip.includes('A run that is not correct counts as taking the time limit.'), planted[1].dataset.tip);
    // A run's own cell: its category, its time and its speedup; its tooltip its wall clock, and the run index's columns.
    by(page, withData('focus', 'toggle-planted-few')).click();
    const wrong = by(page, withData('focus', 'cell-2-planted-few-c1'));
    assert.equal(wrong.textContent, '✗Wrong output60 s · 0.01×');
    assert.ok(wrong.dataset.tip.includes('Time 60 s (counted: the time limit, as the run was not correct). Wall clock 0.5 s. Speedup 0.01×'), wrong.dataset.tip);
    assert.ok(wrong.dataset.tip.includes('its result, the checker\'s verdict, where its time went (the profile) and its output'), wrong.dataset.tip);
    const passed = by(page, withData('focus', 'cell-2-planted-few-c2'));
    assert.equal(passed.textContent, '✓Pass0.55 s · 1.20×');
    assert.ok(passed.dataset.tip.includes('Time 0.55 s (its CPU time, as scored). Wall clock 0.6 s. Speedup 1.20×: round 1\'s mean time on the instance divided by this run\'s.'), passed.dataset.tip);
    const base = by(page, withData('focus', 'cell-1-planted-few-c2'));
    assert.equal(base.textContent, '✓Pass0.66 s');
    assert.ok(base.dataset.tip.includes('No speedup: round 1\'s times are the base.'), base.dataset.tip);
    // The legend names a program's categories, not the judge's.
    const legendBox = by(page, (element) => element.tagName === 'DETAILS' && element.textContent.startsWith('Legend'));
    for (const words of ['Wrong output', 'Crashed', 'Broke the CPU rule', 'Not built', 'Stopped at the limit (no output)', 'its speedup']) assert.ok(legendBox.textContent.includes(words), words);
    assert.ok(!legendBox.textContent.includes('Pass with fix') && !legendBox.textContent.includes('ANSWER.md'), legendBox.textContent);
    assert.ok(!page.textContent.includes('Reference · '), 'no reference line');
  } finally {
    roundsPage.dispose();
  }
});

// /api/evaluation of a program's run (scan.py's evaluation_detail): bad-gor-c2 of round 2, which was not profiled (the
// profile is bad-gor-c1's), and the WRONG run of planted-few.
const PROFILE = {
  ok: true, tool: 'gperftools', samples: 320, seconds: 0.32, sample_seconds: 0.001,
  self: [{ function: 'read_graph', samples: 200, share: 0.625, seconds: 0.2, where: 'solver.cpp:47' }, { function: 'main', samples: 120, share: 0.375, seconds: 0.12, where: 'solver.cpp:102' }],
  total: [{ function: 'main', samples: 320, share: 1, seconds: 0.32, where: 'solver.cpp:102' }],
  lines: [{ line: 'solver.cpp:47  read_graph', samples: 200, share: 0.625, seconds: 0.2 }],
  paths: [{ path: 'main > read_graph', samples: 200, share: 0.625 }],
};
const text = (body, path) => ({ text: body, truncated: false, bytes: body.length, path });
function programDetail(item, category, seconds, speedup) {
  const dir = `/r/mhc/run/rounds/02/evaluation/problem_${item}`;
  const timed = { status: category === 'PASS' || category === 'WRONG' ? 'ok' : 'crash', seconds: seconds + 0.04, user_seconds: seconds - 0.02, sys_seconds: 0.02,
    cpu_seconds: seconds, max_rss_mb: 51.2, exit_code: 0, signal: null, cores: [5], cpus_exceeded: false, timeout_seconds: 60, input: `/r/mhc/jobs/${item.slice(0, -3)}.sp`,
    profiled: false, error: null, output_bytes: 7888898 };
  const verdictOf = category === 'WRONG' ? { correct: false, answer: 'distances', reason: 'node 17: 4 is not its distance (3)', n: 65537, m: 212992 }
    : { correct: true, answer: 'distances', reason: '', n: 40001, m: 59999, reachable: 40001 };
  const result = { id: item, problem: item.slice(0, -3), category, correct: category === 'PASS', score: category === 'PASS' ? 1 : 0, seconds: category === 'PASS' ? seconds : 60,
    speedup, wall_seconds: seconds + 0.04, cpu_seconds: seconds, max_rss_mb: 51.2, status: 'ok', error: null, verdict: verdictOf, profile: null, solver_dir: `${dir}/solver-001` };
  return {
    dir, kind: 'program', evaluation: { problem_id: item, round: 2, problem: item.slice(0, -3) }, result, tokens: null, memory_peak_mb: null, verdict: null,
    problem: '', solution: '', draft: '', fixed_proof: null, solvers: [], judge_dir: null, judge_hidden: null, judges: [],
    program: {
      runs: [{ name: 'solver-001', step: 'solver', dir: `${dir}/solver-001`, result: { ...timed, verdict: verdictOf, correct: verdictOf.correct }, running: false, profiled: false,
        verdict: verdictOf, stdout: text('', `${dir}/solver-001/stdout.txt`), stderr: text('warning: few arcs\n', `${dir}/solver-001/stderr.txt`),
        output_head: text('distances\n0\n-2\n', `${dir}/solver-001/output_head.txt`), profile: null, profile_text: null }],
      profile: { name: 'profile-001', step: 'profile', dir: '/r/mhc/run/rounds/02/evaluation/problem_bad-gor-c1/profile-001', result: { status: 'ok', profiled: true },
        running: false, profiled: true, verdict: null, stdout: null, stderr: null, output_head: null, profile: PROFILE,
        profile_text: text('Where solver\'s time went (gperftools: 320 samples).\n', '/r/mhc/run/rounds/02/evaluation/problem_bad-gor-c1/profile-001/profile.txt') },
      profile_of: 'bad-gor-c1', problem: item.slice(0, -3), card: text(`# ${item.slice(0, -3)}\n\nBAD-GOR (same source).\n`, `/r/mhc/jobs/${item.slice(0, -3)}.md`),
      input: `/r/mhc/jobs/${item.slice(0, -3)}.sp`,
    },
  };
}

test('drawer: a program\'s run: its result and the checker\'s verdict, where its time went, its output and the instance', async () => {
  setup({ '/api/evaluation': (query) => (query.get('dir').includes('planted-few') ? programDetail('planted-few-c1', 'WRONG', 0.5, 0.011) : programDetail('bad-gor-c2', 'PASS', 0.32, 1.25)) });
  const closed = openEvaluation('/r/mhc/run/rounds/02/evaluation/problem_bad-gor-c2');
  await settle();
  const [panel] = dialogs();
  try {
    assert.equal(panel.querySelector('h2').textContent, 'Round 2: bad-gor-c2');
    const tabNames = panel.querySelectorAll('button').filter((element) => element.attributes.role === 'tab').map((element) => element.textContent);
    assert.deepEqual(tabNames, ['Result', 'Profile', 'Output1', 'Instance']);
    const top = panel.textContent;
    assert.ok(top.includes('✓Passround 2bad-gortime 0.32 s · 1.25× speedup · wall clock 0.36 s · peak memory 51 MB'), top);
    for (const words of ['Time0.32 s (its CPU time, as scored)', 'Speedup1.25×: round 1\'s mean time on bad-gor divided by this run\'s',
      'CPU time0.32 s (user 0.3 s, system 0.02 s, of all its processes)', 'Wall clock0.36 s (from its start to the end of its last process)',
      'Peak memory51 MB (max RSS)', 'Endedexit code 0 (status ok)', 'Cores5', 'Output7.5 MB', 'Time limit60 s',
      'The checker\'s verdictCorrectyesAnswerdistancesn40,001m59,999reachable40,001']) assert.ok(top.includes(words), `${words} in ${top}`);
    for (const absent of ['Proof', 'Judge', 'Tokens', 'weighted tokens', 'Base model']) assert.ok(!top.includes(absent), absent);
    // The profile: this run was not profiled, so bad-gor-c1's, by function first.
    by(panel, withData('focus', 'tab-profile')).click();
    const profile = panel.textContent;
    for (const words of ['This run was not profiled.', 'the profile of bad-gor-c1', 'Open bad-gor-c1', 'Where the CPU time went (gperftools, 320 samples, 0.32 s of CPU time)',
      'Self time by function', '62.5%0.2 sread_graphsolver.cpp:47', 'Total time by function', 'By source line', 'Call paths', '62.5%200main > read_graph', 'profile.txt'])
      assert.ok(profile.includes(words), `${words} in ${profile}`);
    // Its output: how the timed run ended, what it printed and the start of its output.
    by(panel, withData('focus', 'tab-output')).click();
    const output = panel.textContent;
    for (const words of ['solver-001', 'timed', 'CPU 0.32 s', 'wall clock 0.36 s', 'It printed nothing on stdout.', 'warning: few arcs', 'distances\n0\n-2']) assert.ok(output.includes(words), `${words} in ${output}`);
    by(panel, withData('focus', 'tab-instance')).click();
    assert.ok(panel.textContent.includes('BAD-GOR (same source).') && panel.textContent.includes('Input: /r/mhc/jobs/bad-gor.sp'), panel.textContent);
  } finally {
    panel.close();
    await closed;
  }
  // A wrong run: what the checker said, and that it counts at the time limit.
  const wrong = openEvaluation('/r/mhc/run/rounds/02/evaluation/problem_planted-few-c1');
  await settle();
  const [other] = dialogs();
  try {
    const words = other.textContent;
    assert.ok(words.includes('✗Wrong output'), words);
    assert.ok(words.includes('The checker rejected the output: node 17: 4 is not its distance (3) The run counts as taking the time limit (60 s).'), words);
    assert.ok(words.includes('Time60 s (counted: the time limit, as the run was not correct)') && words.includes('Correctno'), words);
  } finally {
    other.close();
    await wrong;
  }
});

test('overview and history: a program\'s rounds', async () => {
  setup({ '/api/rounds': structuredClone(PROGRAM_ROUNDS) });
  store.run.run.rounds = structuredClone(PROGRAM_ROUNDS.rounds);
  const page = document.createElement('div');
  try {
    await overviewPage.render(page, {});
    await settle();
    const first = by(page, (element) => (element.attributes.class || '').split(' ').includes('round-row') && element.dataset.focus === 'round-1');
    const second = by(page, (element) => (element.attributes.class || '').split(' ').includes('round-row') && element.dataset.focus === 'round-2');
    assert.ok(first.textContent.includes('seed: the speedups\' base · 100.0% correct · 0.531 s per instance · 2/2 solved · 4 runs: 4 passed'), first.textContent);
    assert.ok(second.textContent.includes('speedup 1.23× seed · 75.0% correct · 0.43 s per instance · 2/2 solved · 4 runs: 3 passed, 1 wrong'), second.textContent);
    assert.ok(second.dataset.tip.includes('its category, time and speedup') && second.dataset.tip.includes('Speedup: the geometric mean'), second.dataset.tip);
    assert.ok(!/weighted tokens|NaN| - /.test(first.textContent + second.textContent), first.textContent + second.textContent);
  } finally {
    overviewPage.dispose();
  }
  const figures = (round, summary, seed) => ({ ...figuresOf(round, summary), seed });
  const runs = structuredClone(RUNS);
  runs.runs[0].rounds = [figures(1, PROGRAM_1, true), figures(2, PROGRAM_2, false)];
  setup({ '/api/runs': runs });
  const history = document.createElement('div');
  try {
    await historyPage.render(history);
    const cell = history.querySelectorAll('tr')[1].children[5];
    assert.equal(cell.textContent, 'R1 100.0% correct · R2 1.23× (75.0%)');
    assert.equal(cell.dataset.tip, 'Round 1: seed: the speedups\' base · 100.0% correct · 0.531 s per instance. '
      + 'Round 2: speedup 1.23× seed · 75.0% correct · 0.43 s per instance.');
  } finally {
    historyPage.dispose();
  }
});

// ------------------------------------------------------------------ the contract
// The pages show no money but this exception: the expected cost in dollars of a round and of the scoring reference (and the
// reference's mean cost of a problem), and in the Rounds view the cost of a run (its cost_usd) and the mean of a problem's
// tries. figures.js writes every dollar figure, and its usd is given only cost_usd figures.
test('contract: the only money is the cost_usd figures, and figures.js writes them', () => {
  const sources = [];
  const walk = (folder) => {
    for (const entry of readdirSync(folder, { withFileTypes: true })) {
      if (entry.isDirectory()) walk(`${folder}${entry.name}/`);
      else if (/\.(js|html|css)$/.test(entry.name)) sources.push([`${folder}${entry.name}`.slice(STATIC.length), readFileSync(`${folder}${entry.name}`, 'utf8')]);
    }
  };
  walk(STATIC);
  assert.ok(sources.length > 20 && sources.some(([name]) => name === 'figures.js'), sources.map(([name]) => name).join());
  let calls = 0;
  for (const [name, text] of sources) {
    if (name !== 'figures.js') {
      assert.doesNotMatch(text, /\$\$\{|\$[0-9]/, `${name} writes a dollar figure`);
      assert.doesNotMatch(text, /\bUSD\b|\b[Dd]ollars?\b/, `${name} speaks of dollars`);
    }
    for (const [, argument] of text.matchAll(/(?<!function )\busd\(([^)]*)\)/g)) {
      calls += 1;
      assert.match(argument, /cost_usd/, `${name}: usd(${argument})`);
    }
  }
  assert.ok(calls >= 4, `${calls} calls of usd`);
});

// ------------------------------------------------------------------ run them
for (const [name, run] of tests) {
  if (process.env.ONLY && !name.includes(process.env.ONLY)) continue;
  try {
    await run();
    console.log(`ok  ${name}`);
  } catch (error) {
    process.exitCode = 1;
    console.log(`FAIL ${name}\n${error.stack}`);
  }
}
