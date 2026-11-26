// A round's expected performance and expected cost, and the scoring reference they are compared with: the helpers the
// Overview, Rounds, Harnesses and History pages share. ui/tests/js/figures.mjs drives them. The code search's rounds
// evaluate a program, not a harness, and their summary gives other figures (its speedup over the seed, its correct rate and
// its time per instance): see "A program's round" below. A summary that gives those reads that way on every page, one
// that gives the expected performance and cost reads as before.
//
// What a workflow's summary may say of a round (the shipped workflow's evaluation says it; a run of another workflow file,
// an older run or the offline demo may not, and the pages then show their other figures): expected_performance, the mean
// over the problems of each one's mean run score (0 to 1, a proof's run scoring 0, 1/3, 2/3 or 1); performance_answer and
// performance_proof, the same over each kind of problem; expected_cost, the mean over the problems of each one's mean run
// cost in weighted tokens; expected_cost_usd, the same in US dollars. Any of them may be missing, and a summary may hold
// mappings (one figure per problem) beside them: only numbers are read. The scoring reference (/api/rounds' `reference`:
// the JSON file a flow's variable scoring_reference names, the search flow's or else another's, `flow`: in the shipped
// matharena workflow its calibrate flow's, datasets/matharena/reference.json; the code search names none) gives the same figures of other runs, and per problem
// their mean score and cost (per_problem). A round's figures are over the problems it evaluated, so the reference's line
// gives its figures over the problems of the run (evaluated, referenceOver), unless they are all of its problems.
//
// Money: the pages measure a run in tokens and show no money (see usage.js), with one exception, so that a round reads
// like the leaderboard it is compared with: the expected cost in US dollars of a round and of the reference, and the
// reference's mean cost of a problem. usd, below, writes every dollar figure of the pages, and only those cost_usd
// figures reach it (ui/tests/js/figures.mjs checks both).

import { h, fmt, plural } from './ui.js';

// A figure that can be shown: a finite number (not a mapping, a text or a missing key).
const known = (value) => typeof value === 'number' && Number.isFinite(value);
const object = (value) => (value && typeof value === 'object' && !Array.isArray(value) ? value : {});

// US dollars: '$0.94', '$12.30', below ten cents '$0.042'; '-' for anything that is not a number.
export function usd(value) {
  if (!known(value)) return '-';
  const amount = Math.abs(value);
  return `${value < 0 ? '-' : ''}$${amount.toFixed(amount < 0.1 && amount > 0 ? 3 : 2)}`;
}

// A performance (0 to 1) as a percentage with one decimal: '87.0%'.
export function percentText(value) {
  return known(value) ? `${(100 * value).toFixed(1)}%` : '-';
}

// A score (0 to 1) with at most three decimals: '1', '0.75', '0.667'.
export function scoreText(value) {
  return known(value) ? String(Number(value.toFixed(3))) : '-';
}

// "87.0% (answer 91.0%, proof 83.0%)"; '' without an expected performance.
export function performanceText(figures) {
  const found = object(figures);
  if (!known(found.expected_performance)) return '';
  const kinds = [['answer', found.performance_answer], ['proof', found.performance_proof]].filter(([, value]) => known(value));
  return percentText(found.expected_performance) + (kinds.length ? ` (${kinds.map(([kind, value]) => `${kind} ${percentText(value)}`).join(', ')})` : '');
}

// "$0.94 per problem (469K weighted tokens)"; the one that is given when the other is not; '' without either.
export function costText(figures) {
  const found = object(figures);
  const dollars = known(found.expected_cost_usd) ? usd(found.expected_cost_usd) : '';
  const weighted = known(found.expected_cost) ? `${fmt.compact(found.expected_cost)} weighted tokens` : '';
  if (dollars && weighted) return `${dollars} per problem (${weighted})`;
  return dollars || weighted ? `${dollars || weighted} per problem` : '';
}

// A round's expected cost against round 1's (`first`: round 1's figures), in weighted tokens when both give them, else in
// dollars: 1.12. null when they do not both give one, or round 1's is not above 0.
export function costRatio(figures, first) {
  for (const key of ['expected_cost', 'expected_cost_usd']) {
    const value = object(figures)[key];
    const base = object(first)[key];
    if (known(value) && known(base) && base > 0) return value / base;
  }
  return null;
}

// "1.12× seed" ('' without a ratio). `name` is what round 1 is called: see firstName.
export function ratioText(figures, first, name = 'round 1') {
  const ratio = costRatio(figures, first);
  return ratio === null ? '' : `${ratio.toFixed(2)}× ${name}`;
}

// What a ratio compares with: the words a run records for its speedups' base when they are not round 1's times (round 1
// sets speedup_base: workflows/matching-search.yaml, whose base is the best of a pool of programs: 'pool best'), else
// 'seed' when its Propose copied the seed harness (its use_seed step ran), else 'round 1'. `entry` is round 1's entry of
// the run index (index.json rounds).
export function firstName(entry) {
  const named = entry && entry.set && typeof entry.set.speedup_base === 'string' ? entry.set.speedup_base.trim() : '';
  if (named) return named;
  return entry && entry.steps && entry.steps.use_seed ? 'seed' : 'round 1';
}

// A round in one line: "87.0% (answer 91.0%, proof 83.0%) · $0.94 per problem (469K weighted tokens) · 1.12× seed"; '' when
// its figures give neither an expected performance nor an expected cost. Without `first` (round 1 itself) there is no ratio.
// A program's round (isProgram) reads as programText writes it.
export function expectedText(figures, first, name) {
  if (isProgram(figures)) return programText(figures, first, name);
  const parts = [performanceText(figures), costText(figures)].filter(Boolean);
  if (first && parts.length) parts.push(ratioText(figures, first, name));
  return parts.filter(Boolean).join(' · ');
}

// What the figures are, for a tooltip.
export const EXPECTED_TIP = 'Expected performance: the mean over the problems of each problem\'s mean run score, overall and for each kind '
  + 'of problem. Expected cost: the mean over the problems of each problem\'s mean run cost, in US dollars and in weighted tokens. Both as '
  + 'the workflow file\'s summary computes them; the ratio compares the expected cost with round 1\'s.';

// ------------------------------------------------------------------ a program's round
// What the code search's summary says of a round (its evaluation runs the round's program k times on every instance, timed
// and checked): speedup, the geometric mean over the instances of each one's geometric-mean speedup (the seed's mean time on
// the instance in round 1, divided by a run's time; a run that is not correct counts as taking the time limit), null in
// round 1, whose times are the base; correct_rate, the mean over the instances of the share of their runs that were correct
// (0 to 1); expected_seconds, the mean over the instances of each one's mean time of its correct runs (null when none was
// correct), and expected_wall_seconds the same of their wall-clock time. A run's time, the one scored, is its CPU time (user
// and system, of all its processes: a busy machine disturbs it far less than the wall-clock time). Beside them it counts the
// runs (runs) and each category: pass, wrong, limit_exceeded, crashes, cpu_rule and build_failures. Any of them may be
// missing; only numbers are read.

// Whether a summary gives a program's figures (a correct rate, a speedup or a time per instance) rather than a harness's.
export function isProgram(figures) {
  const found = object(figures);
  return known(found.correct_rate) || known(found.speedup) || known(found.expected_seconds);
}

// A program's time in seconds, three significant digits below 100 s ("0.531 s", "12.4 s"), as fmt.seconds writes longer ones
// ("5m 00s"); '-' for anything that is not a number.
export function secondsText(value) {
  if (!known(value)) return '-';
  return Math.abs(value) < 100 ? `${Number(value.toPrecision(3))} s` : fmt.seconds(value);
}

// A speedup: "1.23×", from 100 on without decimals ("140×"); '-' for anything that is not a number.
export function speedupText(value) {
  if (!known(value)) return '-';
  return `${Math.abs(value) >= 100 ? Math.round(value) : value.toFixed(2)}×`;
}

// A program's round in parts: [its speedup ("speedup 1.23× seed"; in round 1, whose times are the base: "seed: the speedups'
// base"), its correct rate ("100.0% correct"), its time ("0.53 s per instance", or "no correct run"; with geomean_seconds in
// the summary, "0.41 s geomean · 0.53 s per instance")], each '' when its
// summary does not give it. `name` is what round 1 is called (see firstName); without `first` the round is round 1 itself.
export function programParts(figures, first, name = 'round 1') {
  const found = object(figures);
  const speedup = known(found.speedup) ? `speedup ${speedupText(found.speedup)} ${name}` : !first ? `${name}: the speedups' base` : '';
  const correct = known(found.correct_rate) ? `${percentText(found.correct_rate)} correct` : '';
  const mean = known(found.expected_seconds) ? `${secondsText(found.expected_seconds)} per instance`
    : found.correct_rate === 0 ? 'no correct run' : '';
  // The goal's own figure, when the summary gives it: the geometric mean over the instances of each one's geometric-mean
  // time, a run that is not correct counted at the time limit (geomean_seconds).
  const time = known(found.geomean_seconds) ? [`${secondsText(found.geomean_seconds)} geomean`, mean].filter(Boolean).join(' · ')
    : mean;
  return [speedup, correct, time];
}

// A program's round in one line: "speedup 1.23× seed · 100.0% correct · 0.53 s per instance"; round 1 of a seeded run
// "seed: the speedups' base · 100.0% correct · 0.53 s per instance". '' when its summary gives no program figure.
export function programText(figures, first, name) {
  return isProgram(figures) ? programParts(figures, first, name).filter(Boolean).join(' · ') : '';
}

// The runs of a program's round by category: "8 runs: 6 passed, 1 wrong, 1 crashed"; '' without a count of runs.
const RUN_COUNTS = [['pass', 'passed'], ['wrong', 'wrong'], ['limit_exceeded', 'over the time limit'], ['crashes', 'crashed'],
  ['cpu_rule', 'broke the CPU rule'], ['build_failures', 'not built']];
export function runsText(figures) {
  const found = object(figures);
  if (!known(found.runs)) return '';
  const parts = RUN_COUNTS.filter(([key]) => known(found[key]) && found[key] > 0).map(([key, words]) => `${found[key]} ${words}`);
  return `${plural(found.runs, 'run')}${parts.length ? `: ${parts.join(', ')}` : ''}`;
}

// What a program's figures are, for a tooltip.
export const PROGRAM_TIP = 'Speedup: the geometric mean over the instances of each instance\'s geometric-mean speedup, the mean time of '
  + 'round 1\'s program on the instance (the seed\'s, when round 1 copied it) divided by a run\'s time; a run that is not correct counts as '
  + 'taking the time limit. Round 1\'s times are the base, so it has no speedup. Correct: the mean over the instances of the share of their '
  + 'runs that were correct. Time per instance: the mean over the instances of each one\'s mean time of its correct runs. A run\'s time is '
  + 'its CPU time (user and system, of all its processes), which a busy machine disturbs less than its wall-clock time. All as the '
  + 'workflow file\'s summary computes them.';

// The tooltip of a round's figures: a program's (PROGRAM_TIP, with the wall-clock time per instance when the summary gives it)
// or a harness's (EXPECTED_TIP).
export function figuresTip(figures) {
  if (!isProgram(figures)) return EXPECTED_TIP;
  const wall = object(figures).expected_wall_seconds;
  return known(wall) ? `${PROGRAM_TIP} Wall clock: ${secondsText(wall)} per instance (the same mean of the runs' wall-clock time).` : PROGRAM_TIP;
}

const natural = (a, b) => a.localeCompare(b, undefined, { numeric: true });
const mean = (values) => values.reduce((total, value) => total + value, 0) / values.length;

// Some problem ids in a sentence: "answer-07, proof-12 and 3 more".
function idsText(ids, most = 8) {
  const shown = ids.slice(0, most);
  if (ids.length > most) return `${shown.join(', ')} and ${ids.length - most} more`;
  return shown.length > 1 ? `${shown.slice(0, -1).join(', ')} and ${shown[shown.length - 1]}` : shown.join('');
}

// The problems each round of a run evaluated, for the scoring reference's line: { <round>: [problem ids] }, from /api/rounds'
// answer (`data`). They are the items of the table of the for_each step whose summary gives the rounds' figures (the first
// step of a round's summary that has a table, else the first table) that have a cell in that round, and the live cells of the
// round at work (a cell of the run index that has not finished gives way to its live cell, as on the Rounds page). An item
// counts as the problem it is a run of (the base its cells carry: repeat() runs each problem k times). A discarded try is in
// no average of the summary: a problem whose tries a round all discarded is not among that round's problems.
export function evaluated(data) {
  const found = object(data);
  const tables = object(found.tables);
  const named = (Array.isArray(found.rounds) ? found.rounds : []).map((entry) => Object.keys(object(object(entry).summary))[0])
    .find((name) => name && Object.hasOwn(tables, name));
  const step = named || Object.keys(tables)[0] || null;
  const items = object(step ? object(tables[step]).items : null);
  const live = object(found.live);
  const liveItems = Number.isInteger(live.round) && (!step || !live.step || live.step === step) ? object(live.items) : {};
  const sets = {};
  for (const id of new Set([...Object.keys(items), ...Object.keys(liveItems)])) {
    const cells = object(items[id]);
    const now = Object.hasOwn(liveItems, id) ? object(liveItems[id]) : null;
    const based = [...Object.values(cells), now].find((cell) => cell && typeof cell.base === 'string' && cell.base);
    const problem = based ? based.base : id;
    const rounds = new Set(Object.keys(cells));
    if (now) rounds.add(String(live.round));
    for (const round of rounds) {
      const indexed = Object.hasOwn(cells, round) ? object(cells[round]) : null;
      const cell = indexed && !indexed.state ? indexed : now && round === String(live.round) ? now : indexed;
      if (!cell || cell.category === 'DISCARDED') continue;
      (sets[round] = sets[round] || new Set()).add(problem);
    }
  }
  return Object.fromEntries(Object.entries(sets).map(([round, ids]) => [round, [...ids].sort(natural)]));
}

// The kinds of problem the reference gives a figure for, by how a problem's id starts (datasets/matharena/build.py).
const KINDS = [['answer', 'performance_answer'], ['proof', 'performance_proof']];

// The reference's figures over some problems (`ids`: those a run evaluated), the way a round's summary takes its own: the mean
// over them of each one's mean score (per_problem), overall and over each kind of problem the reference has a figure for, and
// of each one's mean cost in dollars, which is also given in weighted tokens at the reference's own rate (its expected_cost
// over its expected_cost_usd). A figure is given only when every problem it is over has it. With `problems`: how many of the
// ids it has figures for, and `missing`: the others. null when it has no figure for any of them.
export function referenceOver(reference, ids) {
  const found = object(reference);
  const all = object(found.per_problem);
  const had = [];
  const missing = [];
  for (const id of new Set((Array.isArray(ids) ? ids : []).map(String))) {
    const entry = Object.hasOwn(all, id) ? object(all[id]) : {};
    if (known(entry.score) || known(entry.cost_usd)) had.push([id, entry]);
    else missing.push(id);
  }
  const average = (pairs, key) => (pairs.length && pairs.every(([, entry]) => known(entry[key])) ? mean(pairs.map(([, entry]) => entry[key])) : null);
  const figures = { problems: had.length, missing };
  const performance = average(had, 'score');
  if (performance !== null) {
    figures.expected_performance = performance;
    for (const [kind, key] of KINDS) {
      const value = known(found[key]) ? average(had.filter(([id]) => id.startsWith(`${kind}-`)), 'score') : null;
      if (value !== null) figures[key] = value;
    }
  }
  const cost = average(had, 'cost_usd');
  if (cost !== null) {
    figures.expected_cost_usd = cost;
    if (known(found.expected_cost) && known(found.expected_cost_usd) && found.expected_cost_usd > 0) figures.expected_cost = cost * (found.expected_cost / found.expected_cost_usd);
  }
  return performance !== null || cost !== null ? figures : null;
}

// The scoring reference in one line, "Reference · <label>: 87.0% (answer 91.0%, proof 83.0%) · $0.94 per problem (469K
// weighted tokens)", with a tooltip that says what it is and where it comes from; null when there is none, or it gives neither
// an expected performance nor an expected cost. `rounds` ({ <round>: [problem ids] }, see evaluated) are the problems the run's
// rounds evaluated. A round's figures are over those, so the line gives the reference's figures over them: "<label>, on the 2
// problems of this run: ...", "on 3 of the 4 problems of this run (it has no figures for the other)", or "no figures for any
// of the 4 problems of this run". Its own figures are the line when the run evaluated all of its problems (or nothing yet), or
// when it has no figures per problem ("over all its problems"); else the tooltip gives them. The tooltip also names the
// problems of the run it has no figures for, and gives its figures over the problems of each round that had fewer of them.
export function referenceLine(reference, rounds) {
  const found = object(reference);
  const whole = expectedText(found);
  const count = Object.keys(object(found.per_problem)).length;
  const sets = Object.entries(object(rounds)).map(([round, ids]) => [round, Array.isArray(ids) ? [...new Set(ids.map(String))] : []])
    .filter(([, ids]) => ids.length).sort((a, b) => natural(a[0], b[0]));
  const run = [...new Set(sets.flatMap(([, ids]) => ids))].sort(natural);
  const over = run.length && count ? referenceOver(found, run) : null;
  // Its own figures: the run evaluated every problem it has figures for (or none yet), or it has no figures per problem.
  const own = !run.length || !count || (over !== null && !over.missing.length && over.problems === count);
  const words = own ? whole || (over ? expectedText(over) : '') : over ? expectedText(over) : '';
  // It has figures for none of the run's problems: the line says so, the tooltip gives its own.
  const none = !words && run.length > 0 && Boolean(whole);
  if (!words && !none) return null;
  const missing = over ? over.missing : [];
  const fewer = over ? sets.filter(([, ids]) => ids.length < run.length) : [];
  const notes = [
    missing.length ? `it has no figures for ${missing.length === 1 ? 'the other' : `the other ${missing.length}`}` : '',
    fewer.length === 1 ? `round ${fewer[0][0]} had ${fewer[0][1].length} of them` : fewer.length ? `rounds ${idsText(fewer.map(([round]) => round))} had fewer` : '',
  ].filter(Boolean);
  const scope = !run.length || none ? '' : !count ? 'over all its problems (it has no figures per problem)' : own && !notes.length ? ''
    : `on ${missing.length ? `${over.problems} of the` : 'the'} ${plural(run.length, 'problem')} of this run${notes.length ? ` (${notes.join('; ')})` : ''}`;
  const label = typeof found.label === 'string' && found.label ? found.label : '';
  const site = object(found.site);
  const siteWords = expectedText(site);
  const about = [known(site.questions) ? plural(site.questions, 'question') : '', typeof site.date === 'string' ? site.date : ''].filter(Boolean).join(', ');
  const tip = [
    `What each round's figures are compared with: the same figures of the runs this file describes${own || none ? '' : ', over the problems of this '
      + 'run it has figures for (the mean of its figures for each problem, per_problem; the weighted tokens at the rate of its own expected cost)'}.`,
    missing.length ? `It has no figures for ${idsText(missing)}: the line leaves ${missing.length === 1 ? 'it' : 'them'} out.` : '',
    ...fewer.map(([round, ids]) => {
      const part = referenceOver(found, ids);
      return `Round ${round} had ${ids.length} of them${part && part.missing.length ? ` (${part.problems} with figures)` : ''}${part ? `: ${expectedText(part)}` : ', none with figures'}.`;
    }),
    !own && whole ? `Over all its ${plural(count, 'problem')}: ${whole}.` : '',
    known(found.runs) ? `${plural(found.runs, 'run')}${known(found.ci_performance) ? `; the expected performance ±${(100 * found.ci_performance).toFixed(1)} points (95%)` : ''}.` : '',
    siteWords ? `${typeof site.note === 'string' && site.note ? site.note : 'Its site'}${about ? ` (${about})` : ''}: ${siteWords}.` : '',
    typeof found.file === 'string' && found.file
      ? `From ${found.file} (the variable scoring_reference${typeof found.flow === 'string' && found.flow ? ` of the flow ${found.flow}` : ''}).` : '',
  ].filter(Boolean).join(' ');
  const head = [label, scope].filter(Boolean).join(', ');
  const shown = words || `no figures for ${run.length === 1 ? 'the problem' : `any of the ${run.length} problems`} of this run`;
  return h('p', { class: 'small muted', tip }, h('strong', null, 'Reference'), ` · ${head ? `${head}: ` : ''}${shown}`);
}

// What the reference says of one problem (its per_problem entry), for the tooltip of that problem's row: "Reference (<label>):
// mean score 0.667 and mean cost $1.39 over 2 runs."; '' when it says nothing of it.
export function problemReference(reference, id) {
  const found = object(reference);
  const all = object(found.per_problem);
  const entry = Object.hasOwn(all, id) ? object(all[id]) : {};
  const parts = [known(entry.score) ? `mean score ${scoreText(entry.score)}` : '', known(entry.cost_usd) ? `mean cost ${usd(entry.cost_usd)}` : ''].filter(Boolean);
  if (!parts.length) return '';
  const label = typeof found.label === 'string' && found.label ? ` (${found.label})` : '';
  return `Reference${label}: ${parts.join(' and ')}${known(entry.runs) ? ` over ${plural(entry.runs, 'run')}` : ''}.`;
}
