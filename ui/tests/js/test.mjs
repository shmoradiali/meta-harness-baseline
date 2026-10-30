// Drives the page's own modules in node, with a minimal DOM (dom.mjs) and the API answers of fixtures/ (the shapes of
// SPEC 11.9: /api/workflow with its outline, /api/plan, /api/state, /api/rounds, /api/library, /api/ledger, /api/call,
// /api/evaluation, /api/problems, /api/usage). The flow is the shipped one (U13): a round is one Propose and one Evaluate,
// and the last round's Evaluate leads to Final evaluate. The states: a search paused after round 1 (next is Propose of round 2),
// a search running (an evaluation in progress), a search blocked in a Propose, a finished search with its handover, and a research
// session in each state. It checks what the pages show (the diagram drawn from the workflow file's flows, the rounds view, the
// research card, the warnings, the Settings editor, the call page) and what the dialogs send. The last area reads every page
// source: nothing a person reads says "student", and nothing speaks of money but its one exception, the expected cost of a
// round and of the scoring reference in dollars, which only figures.js writes (the area figures checks it, with the rounds'
// expected performance and cost, the scoring reference, PARTIAL and the mean score, on answers of its own).
// Run it with `node ui/tests/js/test.mjs`; ui/tests/test_js.py runs it when node is there. ONLY=<part of a name> runs just the tests
// whose names have it.
//
// The fixtures are the hand-written ones or the ones recorded by ui/tests/record_fixtures.py from fake runs: both pass. Keep the
// file names and the state each one holds. The figures, ids, lines, labels and texts the assertions compare are taken from the
// fixtures; the page's own words are literal. setup() starts every test from real providers (a recorded demo has every model a
// stand-in) and a test that needs anything else changes a copy. What the tests need of the fixtures (the rest is free):
//   workflow.json   /api/workflow of a copy of the shipped workflow.yaml (path, label, sha256, outline, warnings, stand_ins): flows.search =
//                   propose (new_round; steps use_seed + proposal) -> evaluate (steps harness + evaluation; arrows "next round" and
//                   "last round") -> final_evaluate (step handover: a choose step with `order`, provisional); flows.research; the models
//                   proposer, researcher, base_model (Codex) and judge; runner.codex_sub_agents; flows.search.variables.rounds, .seed_harness
//   paused.json     paused after round 1 (reason requested), next {round 2, propose, proposal}; run.rounds[0].steps has harness and evaluation
//                   (and use_seed when the run was seeded: the tests read the "seed" words from it); 3 or more problems in round 1
//   running.json    an evaluation under way: rounds.live.items holds its cells (a mix of scored, solving, judging, queued is checked when
//                   present), a job of this UI (state.job)
//   blocked.json    paused blocked in the Propose of a round (step proposal): now.message and now.blocked set
//   finished.json   2 or more rounds done, 2 or more problems with cells in rounds 1 and 2, the handover step in the last round
//                   (run.handover with in_round, folder and a ranking of every round), rounds in the outline = rounds done
//   research.json   the research part of /api/state in each state (never, empty, running, paused, blocked, finished, abandoned), each with
//                   the `now` it was recorded at; the research job; the render answer
//   calls.json      /api/call details: proposal (request.template and values), research_resumed (request.resumed_from), judge_v2 (judge),
//                   judge_v1, goal (goal.turn_inputs);  evaluation.json: imported and v2;  ledger.json, library.json, problems.json,
//                   usage.json (an /api/usage answer with a weekly limit), texts.json (the texts of workflow.json by key), boot.json,
//                   flows_generic.json (evaluate_first, propose_then_end, counter: the flows of other YAMLs)
//   runs.json       hand-written: /api/runs of the runs folder that holds paused.json's run (run: current, paused) with a cancelled run
//                   (tcs4), a finished one (run-2) and one of the old format (tcs-v1), newest first; /api/runs/view of each by name
//   tokens.json     hand-written in the server's shapes (ui/tests/test_tokens.py checks them against a real answer): /api/tokens of
//                   problem p1 of round 1, of round 1 (problems p1 and p2), of the proposer of all rounds, and of the whole run
//                   without its calls (the Overview's chart)
// The tests set up what they need of any other state by changing a copy of these (see setup()).

// The areas run one after the other (importing a module that waits at its top level returns when it has finished). Each file is
// a list of tests; every test starts from setup(), so none depends on the one before it. An area whose file is not in this
// checkout is skipped, with a line that says so (of this repository only figures.mjs is committed; the others, and the
// fixtures they need, are local to the machine they were written on).
import { existsSync } from 'node:fs';

for (const area of ['overview', 'dialogs', 'research', 'rounds', 'settings', 'calls', 'pages', 'history', 'tokens', 'sessions', 'figures', 'contract']) {
  if (!existsSync(new URL(`./${area}.mjs`, import.meta.url))) {
    console.log(`skip ${area}: ${area}.mjs is not in this checkout`);
    continue;
  }
  await import(`./${area}.mjs`);
}
