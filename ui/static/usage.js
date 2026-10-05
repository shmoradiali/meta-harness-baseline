// Tokens, the weekly limit and memory (RAM): the pure helpers every page shares. Nothing here is money:
// runs are measured in tokens by kind, in weighted tokens (what the selection rule compares), in points of
// the account's weekly limit and in MB of resident memory. ui/tests/js/test.mjs drives these directly.

import { fmt } from './ui.js';

// The kinds of tokens, in the order the stacked bars and tables show them. `output` is the visible output
// (the reasoning apart); Codex reports reasoning tokens, Claude Code its thinking tokens when it does.
export const KINDS = [
  { key: 'fresh_input', label: 'Fresh input', color: 'var(--series-1)', tip: 'Input tokens neither read from nor written to the cache.' },
  { key: 'cached_input', label: 'Cached input', color: 'var(--series-2)', tip: 'Input tokens read from the cache: the context resent on every step of an agent session.' },
  { key: 'cache_write', label: 'Cache write', color: 'var(--series-3)', tip: 'Input tokens written to the cache for reuse.' },
  { key: 'output', label: 'Visible output', color: 'var(--series-4)', tip: 'What the model wrote: messages, tool calls and code, without its reasoning.' },
  { key: 'reasoning', label: 'Reasoning', color: 'var(--series-5)', tip: 'Reasoning tokens (Codex) or thinking tokens (Claude Code, where it reports them).' },
];

// The parts of an episode's memory, as the samplers name them.
export const MEMORY_ROLES = [
  { key: 'student', label: 'Base model CLIs', color: 'var(--series-1)', tip: 'The codex exec / claude processes of the episode\'s calls.' },
  { key: 'tool', label: 'Tools', color: 'var(--series-2)', tip: 'What those CLIs started: shells, commands, code-mode hosts.' },
  { key: 'sandbox', label: 'Sandbox', color: 'var(--series-3)', tip: 'The codex sandbox wrapper around the harness.' },
  { key: 'harness', label: 'Harness program', color: 'var(--series-4)', tip: 'The harness\'s own Python process.' },
];

// run.py's default ratios when a base model's input weight is not above 0 (and Codex's default settings).
export const FALLBACK_WEIGHTS = { fresh_input: 1, cached_input: 0.1, cache_write: 1.25, output: 5 };

const num = (value) => (typeof value === 'number' && Number.isFinite(value) && value >= 0 ? value : 0);

// What one token of each kind counts against one fresh input token, from a base model's price_* settings
// ({input, cached_input, cache_write, output} or price_input ... keys). Only the ratios matter.
export function weightsOf(prices) {
  const value = prices || {};
  const pick = (name) => num(value[name] !== undefined ? value[name] : value['price_' + name]);
  const base = pick('input');
  if (!(base > 0)) return { ...FALLBACK_WEIGHTS };
  return { fresh_input: 1, cached_input: pick('cached_input') / base, cache_write: pick('cache_write') / base, output: pick('output') / base };
}

// The breakdown of inclusive figures ({input, cached, cache_write, output, reasoning}, as the ledger and
// result.json usage hold them) with its weighted tokens (to one decimal): the same arithmetic as
// ledger.breakdown and the core's runtime.tokens_block.
export function breakdown(usage, weights) {
  const u = usage || {};
  const w = weights || FALLBACK_WEIGHTS;
  const cached = num(u.cached);
  const write = num(u.cache_write);
  const reasoning = num(u.reasoning);
  const found = {
    fresh_input: Math.max(num(u.input) - cached - write, 0),
    cached_input: cached,
    cache_write: write,
    output: Math.max(num(u.output) - reasoning, 0),
    reasoning,
  };
  found.total = found.fresh_input + found.cached_input + found.cache_write + found.output + found.reasoning;
  found.weighted = Math.round((found.fresh_input * num(w.fresh_input) + cached * num(w.cached_input) + write * num(w.cache_write)
    + (found.output + reasoning) * num(w.output)) * 10) / 10;
  return found;
}

// The breakdown of a ledger row, an evaluation or a total: its own `tokens` block, else one worked out from
// its inclusive `usage` and `weights`; null when it has neither.
export function tokensOf(row) {
  if (!row) return null;
  if (row.tokens && typeof row.tokens === 'object') return row.tokens;
  if (row.usage && typeof row.usage === 'object' && 'input' in row.usage) return breakdown(row.usage, row.weights);
  return null;
}

// "1.2M weighted · 3.4M tokens: 120K fresh input, 3.1M cached input, …" for tooltips and table cells.
export function tokenTip(tokens, prefix = '') {
  if (!tokens) return 'No token figures.';
  const parts = KINDS.map((kind) => `${fmt.compact(tokens[kind.key])} ${kind.label.toLowerCase()}`).join(', ');
  return `${prefix}${fmt.compact(tokens.weighted)} weighted tokens · ${fmt.compact(tokens.total)} tokens: ${parts}.`;
}

// The weights in words: "cached ×0.1, cache write ×1.25, output ×5 (per fresh input token)".
export function weightsText(weights) {
  if (!weights) return '';
  const x = (value) => '×' + Number(Number(value).toPrecision(3));
  return `fresh input ×1, cached input ${x(weights.cached_input)}, cache write ${x(weights.cache_write)}, output ${x(weights.output)}`;
}

const plural = (number, word) => `${fmt.int(number)} ${word}${number === 1 ? '' : 's'}`;

// runtime's startup watchdog: a CLI that prints nothing for this long after it starts is stalled.
export const STARTUP_WATCHDOG = 120;

// A call in flight whose CLI has printed nothing yet: its prompt is not known to be sent. After the
// startup watchdog's time this is a likely startup stall. { text, stalled } or null.
export function silence(live, started, now = Date.now() / 1000) {
  if (!live || !live.silent) return null;
  const quiet = started ? Math.max(0, now - started) : null;
  const stalled = quiet !== null && quiet > STARTUP_WATCHDOG;
  const prompt = live.prompt_tokens ? `its prompt (about ${fmt.compact(live.prompt_tokens)} tokens) is not known to be sent yet` : 'nothing is known to be sent yet';
  return {
    stalled,
    text: `no output from the CLI${quiet !== null ? ' for ' + fmt.seconds(quiet) : ' yet'}: ${prompt}`
      + (stalled ? '; possibly a startup stall' : ''),
  };
}

// The live figure of a call in flight, in words: never a bare 0, "at least" and an estimate, except for a
// goal session, whose server reports its running total (`live.exact`). `started` (epoch seconds) dates a
// CLI that has printed nothing yet.
export function liveText(live, started, now = Date.now() / 1000) {
  if (!live) return 'in flight: no event yet';
  const quiet = silence(live, started, now);
  if (quiet) return quiet.text;
  if (!live.tokens) return 'in flight: no event yet';
  const steps = live.steps || {};
  const parts = [];
  if (steps.commands) parts.push(plural(steps.commands, 'command'));
  if (steps.searches) parts.push(`${fmt.int(steps.searches)} search${steps.searches === 1 ? '' : 'es'}`);
  if (steps.edits) parts.push(plural(steps.edits, 'file edit'));
  const tokens = live.tokens.total > 0
    ? (live.exact ? `${fmt.compact(live.tokens.total)} tokens so far (exact: the thread's running total)` : `at least ${fmt.compact(live.tokens.total)} tokens (estimate)`)
    : 'just started, no tokens reported yet';
  return [tokens, steps.model_steps ? plural(steps.model_steps, 'model step') + (parts.length ? ` (${parts.join(', ')})` : '') : null].filter(Boolean).join(' · ');
}

// The limits a harness run had, in words (its launch.json): the workflow's own, which a harness can neither see
// nor change. '' when nothing is recorded. A zero call cap says that the workflow sets none, because a harness
// can have limits of its own.
export function limitsText(limits) {
  const found = limits && typeof limits === 'object' ? limits : {};
  if (!Object.keys(found).length) return '';
  const calls = Number(found.max_calls) > 0 ? `${fmt.int(found.max_calls)} calls per problem`
    : 'no call limit in the workflow (a harness can have limits of its own)';
  const time = Number(found.problem_timeout_seconds) > 0 ? `${fmt.seconds(found.problem_timeout_seconds)} per problem` : 'no time limit';
  const tokens = Number(found.problem_token_limit) > 0 ? `${fmt.compact(found.problem_token_limit)} weighted tokens per problem` : null;
  const parallel = Number(found.max_parallel_calls) > 0 ? `${fmt.int(found.max_parallel_calls)} at a time` : null;
  return [calls, time, tokens, parallel].filter(Boolean).join(', ');
}

// Why a run was paused, in the words of paused.json's interruption.kind (and of an evaluation's state.json).
const PAUSE_KINDS = {
  usage_limit: 'the usage limit was reached',
  outage: 'the provider or the network kept failing',
  stopped: 'it was stopped (Pause, or Ctrl+C in a terminal)',
};

export function pauseReason(pause) {
  const found = pause && typeof pause === 'object' ? pause : {};
  const why = PAUSE_KINDS[found.kind] || (found.kind ? String(found.kind) : '');
  return [why, found.detail && found.detail !== found.kind ? String(found.detail) : ''].filter(Boolean).join(': ');
}

// Where a problem was stopped (an evaluation's `stopped_at`: limit time or tokens, limit_value, used), in words.
export function stoppedAtText(stopped) {
  if (!stopped) return 'a limit was reached';
  const time = stopped.limit === 'time';
  const show = (value) => (time ? fmt.seconds(value) : `${fmt.compact(value)} weighted tokens`);
  const known = (value) => value !== null && value !== undefined;
  return `the ${time ? 'time' : 'token'} limit${known(stopped.limit_value) ? ` of ${show(stopped.limit_value)}` : ''} was reached`
    + (known(stopped.used) ? ` (used ${show(stopped.used)})` : '');
}

// At most `limit` points, evenly spaced, the first and the last kept (the server already does this; the page
// does it again for anything it builds itself).
export function downsample(points, limit = 300) {
  const list = Array.isArray(points) ? points : [];
  if (list.length <= limit || limit < 3) return list.slice();
  const step = (list.length - 1) / (limit - 1);
  const kept = new Set();
  for (let index = 0; index < limit; index += 1) kept.add(Math.round(index * step));
  return [...kept].sort((a, b) => a - b).map((index) => list[index]);
}

// A time to come, in words: "in 3h 20m (21:40)".
export function when(epoch, now) {
  if (!epoch) return '-';
  const left = epoch - now;
  return `${left > 0 ? 'in ' + fmt.seconds(left) : fmt.seconds(-left) + ' ago'} (${fmt.time(epoch)})`;
}

// The weekly-limit panel in words (/api/limits): a headline and the lines under it.
export function limitSummary(limits, now) {
  if (!limits || !limits.codex) {
    const why = limits && limits.missing ? 'the codex command is not on PATH for the UI server'
      : limits && limits.error ? limits.error : 'no reading yet';
    return { headline: 'Codex weekly limit: not available', used: null, lines: [`Not available (${why}).`], warnings: [] };
  }
  const codex = limits.codex;
  const used = Number(codex.used_percent);
  const lines = [];
  lines.push(`Window resets ${when(codex.resets_at, now)}${codex.window_minutes ? `; the window is ${fmt.seconds(codex.window_minutes * 60)} long` : ''}.`);
  if (limits.spent_since_start !== null && limits.spent_since_start !== undefined) {
    const base = limits.baseline;
    lines.push(`Spent since the run started, account-wide: ${fmt.points(limits.spent_since_start)}`
      + (base ? ` (from ${fmt.points(base.used_percent)}${base.estimated ? ', an estimate made from the Codex session files' : ''})` : '')
      + (limits.spent_note ? `; ${limits.spent_note}` : '') + '.');
  }
  if (limits.burn_per_hour !== null && limits.burn_per_hour !== undefined) {
    lines.push(`Account pace: ${fmt.points(limits.burn_per_hour)} an hour (${limits.burn_basis}).`);
    lines.push(limits.projected_full_at ? `At the account's pace the limit is reached ${when(limits.projected_full_at, now)}.` : "At the account's pace the limit is not reached.");
  } else {
    lines.push('Account pace: not enough history yet (it needs a step of the window at least 8 minutes old).');
  }
  if (codex.full_resets) lines.push(`The account holds ${fmt.int(codex.full_resets)} free full reset${codex.full_resets === 1 ? '' : 's'} of the window.`);
  const age = limits.reading_age;
  lines.push('Account-wide: it includes everything this Codex account does, not only this run. '
    + `Read ${age !== null && age !== undefined ? fmt.seconds(age) + ' ago' : 'just now'}${limits.source === 'monitor' ? " by the run's monitor" : ''}.`);
  return { headline: `Codex weekly limit: ${fmt.points(used)} used`, used, lines, warnings: limits.warnings || [] };
}

// Who used the window since the run started (estimates): this run, the account's other Codex sessions and
// what neither explains. { lines, others: [one line per kind of session], louder: a sentence or null } or null.
export function attributionSummary(limits, now) {
  const a = limits && limits.attribution;
  if (!a) return null;
  const credits = (value) => `~${fmt.int(Math.round(value || 0))} credits`;
  const points = (value) => `~${Number(value || 0).toFixed(1)} points`;
  const lines = [];
  lines.push(`This run: ${credits(a.run_credits)} (${points(a.run_points)}) in its finished Codex calls`
    + (a.run_in_flight_credits ? `, and at least ${credits(a.run_in_flight_credits)} (${points(a.run_in_flight_points)}) in the calls still running` : '')
    + (a.run_unpriced_calls ? `; ${plural(a.run_unpriced_calls, 'call')} of a model the rate card does not list not counted` : '') + '.');
  const others = [];
  if (a.other) {
    lines.push(`Other Codex sessions on this account: ${credits(a.other.credits)} (${points(a.other.points)}) in ${plural(a.other.threads, 'thread')}.`);
    for (const group of a.other.groups || []) {
      others.push(`${group.where}: ${plural(group.threads, 'thread')}${group.subagents ? ` (${plural(group.subagents, 'sub-agent')})` : ''}, `
        + `${group.model || 'model unknown'}${group.effort ? ' · ' + group.effort : ''}, ${credits(group.credits)}`
        + (group.last ? `, newest request ${when(group.last, now)}` : '')
        + ((group.folders || []).length ? ` · in ${group.folders.join(', ')}${group.more_folders ? ` and ${plural(group.more_folders, 'other folder')}` : ''}` : ''));
    }
    if (a.unexplained_points !== null && a.unexplained_points !== undefined) {
      lines.push(a.unexplained_points >= 0
        ? `Not explained by either: ${points(a.unexplained_points)} (for example what the calls in flight used beyond their lower bound, or another rate than the plan's).`
        : `The estimates add up to ${points(-a.unexplained_points)} more than the window rose: the credits per point of the plan are only approximate.`);
    }
  } else if (a.pending) {
    lines.push('Other Codex sessions on this account: being read from the session files…');
  }
  if (a.burn_run_per_hour) {
    lines.push(`This run's own pace: ${points(a.burn_run_per_hour)} an hour`
      + (a.projected_full_at_run ? `; alone it would use up the window ${when(a.projected_full_at_run, now)}` : '') + '.');
  }
  lines.push(`Estimates: tokens at OpenAI's credit rate card, ${fmt.int(Math.round(a.credits_per_point))} credits a point (${a.basis}${a.plan ? ', plan ' + a.plan : ''})`
    + (a.measured_credits_per_point ? `; measured since the run started: about ${fmt.int(Math.round(a.measured_credits_per_point))}` : '') + '.');
  const louder = a.other && a.other.credits > (a.run_credits || 0) + (a.run_in_flight_credits || 0)
    ? 'Most of what the window rose since the run started went to other Codex sessions on this account, not to this run.' : null;
  return { lines, others, louder };
}

// What happens to a call that hits the limit, by the code the run runs (the server's pauses_supported).
export function limitConsequence(limits) {
  const supported = limits ? limits.pauses_supported : null;
  if (supported === true) return ' A call that hits the limit pauses the whole run, goal threads included, with everything saved; Continue resumes it once the limit is reset or lifted.';
  if (supported === false) return " This run's code is not the one next to this UI, so what a call that hits the limit does is not known here: the run's console tells.";
  return '';
}

// Claude Code's own report (rate_limit_event), in words.
export function claudeSummary(claude) {
  if (!claude || claude.seven_day === null || claude.seven_day === undefined) return null;
  const parts = [`7-day: ${Math.round(claude.seven_day * 100)}% used`];
  if (claude.five_hour !== null && claude.five_hour !== undefined) parts.push(`5-hour: ${Math.round(claude.five_hour * 100)}%`);
  return `Claude Code (account-wide), ${parts.join(', ')}, as its newest call in this run reported it ${fmt.seconds(claude.age || 0)} ago.`;
}

// Sums of breakdowns.
export function addTokens(total, tokens) {
  const sum = total || { fresh_input: 0, cached_input: 0, cache_write: 0, output: 0, reasoning: 0, total: 0, weighted: 0 };
  for (const key of ['fresh_input', 'cached_input', 'cache_write', 'output', 'reasoning', 'total', 'weighted']) sum[key] += num((tokens || {})[key]);
  return sum;
}

// A record as a CLI wrote it, without the money fields some of them carry (Claude Code's total_cost_usd,
// costUSD): the run is measured in tokens, so those are left out of what the page shows.
export function withoutMoney(value) {
  if (Array.isArray(value)) return value.map(withoutMoney);
  if (!value || typeof value !== 'object') return value;
  const kept = {};
  for (const [key, item] of Object.entries(value)) {
    if (/cost|usd/i.test(key)) continue;
    kept[key] = withoutMoney(item);
  }
  return kept;
}
