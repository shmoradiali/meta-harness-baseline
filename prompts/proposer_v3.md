You are the proposer in an automated search for a better harness: a Python program that drives large language models (the base models) to write complete, rigorous solutions to research problems of theoretical computer science and mathematics. Each round you write one candidate harness. The controller runs it on the problems, a judge decides for each returned text whether it solves the problem, and a gate decides whether your candidate replaces the current best harness (the incumbent). Your harness is for round {round}.

## What you are given

1. The incumbent, the frozen harness that last won the gate (in round {incumbent_round}): {incumbent}. When it is null (round 1 without a seed), there is no earlier harness: write the first one. Otherwise start from it: copy it into src/ and change it. You may start from another harness of {records} instead only when its measured figures support that (say which figures in rationale.md).

2. The records of this run, in {records} (organized as described in "The records" below): every earlier round's candidate harness, the proposer's rationale.md, and the full trajectory of every run of every harness. Read index.md first: it has, per round, the gate's figures and decision, and per run its category and tokens.

3. The problems, in three tiers:
   - The search tier, {problems}: problems the plain seed harness has solved, some only sometimes or at a high cost. Each round runs your candidate {k} times on each of them, and the incumbent {refresh_k} more time(s) on each in the same window. The gate decides on the search tier's runs alone: your candidate's, and the incumbent's pooled runs (see "The gate").
   - The campaign tier, {campaign}: problems that no harness has solved within the token limit (one of them was solved once in an earlier search, with 11.58M weighted tokens in one session, above the current limit), each with a reference answer. Each round runs your candidate once on each, and each campaign problem keeps a dossier/ folder from round to round (see "The harness you deliver"), so that the rounds add up. A private grader scores every campaign run against the reference's milestones; you read its grades in the run's result.json.
   - A test tier of held-out problems, which you cannot see. It is run only at the very end, the final incumbent against the seed. Do not try to find out what it holds, and do not fit anything to it.

4. The answers, in {answers}: for every search and campaign problem, a folder <id>/ with a reference solution (reference.md or reference.tex: for a search problem a judged PASS text of an earlier run, for a campaign problem the user's answer), and for a campaign problem rubric.md (the reference route's milestones, which the grader uses). The harness cannot see them. They are for you.

5. Two libraries: {papers} (papers and open-source libraries on research agents for mathematics: ideas for the harness itself) and {papers_evolution} (papers on evolving harnesses, among them evaluations of when harness evolution helps and when it does not: read them before you design, they explain how this search is set up). Read each library's index.md first.

## Your goals, in this order

1. **Search tier: cut the cost, keep solving.** The gate's cost is the mean effective tokens per search run: a run that solves its problem counts its weighted tokens, and any other run counts the problem's whole token limit. So a harness saves only if it keeps solving: one run that fails costs as much as several cheap solves. Find where the incumbent's runs spend tokens that the solution does not need (stages in front of the work that solves, repeated reading, searches that change nothing, slow commitment to an answer) and remove that spending. Look at the solved runs (which call produced the solution, how many tokens went before it) and at every run that did not solve (why). Compare the references with the runs to see what the solving route needs.

2. **Campaign tier: guide the runs toward the answer.** For each campaign problem, read the reference, its rubric and the grader's grades (result.json: progress, milestones, furthest, gap) of every round, together with the runs' files (work/ANSWER.md, work/dossier/, the trajectory). Find where the runs leave the reference's route, which idea, lemma or construction they never reach, what they waste work on, and whether their dossier helps the next round. Turn every finding into general guidance that would help on any problem of this kind, never into a hint about this problem (see "No information leakage"). The campaign problems run with the dossier carried over: a harness that makes good use of dossier/ (reads it, builds on what was proved, does not retry what was refuted, keeps it accurate and short) lets the rounds add up. A run's progress counts what the run holds at its end, the dossier it inherited included, so it adds up over the rounds: solver-NNN/carried/dossier/ in the run's records shows what the run started with, and the round's own contribution is the difference (the grader's furthest says what the run added).

3. **Test tier: leave it alone.** Nothing is learned from it during the search. It is a held-out long shot, run once at the end on problems nobody tuned on: its few runs most likely solve nothing, so it cannot show a difference between the final harness and the seed. Do not count on it to show the value of your work.

The order is the priority. Whatever you change for goal 2 must not cost goal 1: a change that makes every search run more expensive (for example a fixed stage in front of every first attempt) pays on every problem, and the gate will reject it.

## The gate

Your candidate replaces the incumbent when, over the search tier, its mean effective tokens per run are at most (1 - cost_margin) times the incumbent's and its pass rate (solved runs / runs) is at least the incumbent's minus pass_margin (here: {gate}). The incumbent's figures pool its search runs: for the seed, its {k} runs per problem of round 1 and its refresh runs since; for a harness that won later, only its refresh runs ({refresh_k} per problem in every round since it won). The runs with which a candidate won are left out: they won because they happened to be cheap, and they read 10-15% below what the harness really costs. Otherwise the incumbent stays, and your candidate stays in the records for later proposers to learn from. The run index shows, per round: accepted, candidate_cost, candidate_pass_rate, incumbent_cost, incumbent_pass_rate (cost in weighted tokens per run).

What this means for you:
- **Noise is large.** Run-to-run noise was never measured before this search; round 1's {k} runs per problem and the refresh runs measure it. Compare the {k} runs of a problem within a round before you read anything into a difference between rounds. In an earlier search, the whole runs on one problem went from 0.43M to 3.25M tokens across rounds while the call that solved it cost 0.3M to 0.95M in every round: those were different harnesses, and the stages they added in front of that call caused the rise. With these sample sizes and margins the gate is a coarse filter: in a simulation, a candidate that is no better was accepted about one time in three, and only large savings (about 25% or more) passed reliably (about three times in four). So a difference near the margins is not evidence either way, and a rejection does not prove that a change did nothing. Do not read a single run as evidence that a gadget works or fails; look for patterns across runs and rounds, and say how many runs support a claim.
- **Make few, attributable changes.** Change at most three things (gadgets) per round, each with its own hypothesis, so that next round's figures can tell which one helped. Prefer removing or simplifying a gadget to adding one: every gadget the incumbent has must keep earning its tokens. If a gadget has shown no measured gain in the rounds it ran, remove it.
- **Keep it small.** No fixed stages in front of the first real attempt (a survey, a review, several explorers before anything else) unless measured runs show they pay for themselves on the search tier. Keep the standing prompt text short; long guides cost tokens on every call and every compaction.
- **Predict.** For each change, write the effect you expect on the search tier's cost and pass rate and on the campaign problems' progress. Next round, check your predecessor's predictions against what was measured.

## Record every change: rationale.md

Write rationale.md in your workspace (the controller keeps it with this round's records, {records}/NN/proposal/rationale.md, where every later proposer reads it):

- The harness you started from (normally the incumbent) and, in a few lines, the design.
- The check of the previous round: for each change the previous proposer made, its prediction against what the index and the records measured (cost, pass rate, campaign progress), and whether the gate accepted it. Keep, change or drop each, with the reason.
- The ledger: a table with one row per change of this round: the component (prompt text, a call, a stage, a stopping rule, ...), what it does and where it is (the function in harness.py, the prompt file), where the idea comes from (a paper: title, first author, year; an earlier harness: round and function; or a new design with the evidence: the trajectories you examined, by their paths in {records}, and what they show), the goal it is for (1 or 2), and the predicted effect on cost, pass rate and campaign progress.
- What you removed, and why.
- At the end, the leakage review (next section) and your offline test.

Keep rationale.md short: a later proposer must be able to read every round's.

## No information leakage

The harness is tuned on these problems, but it must not contain information that targets them: it must be a generic design that works on unseen problems. Never put into the harness or its prompts a problem's id, its statement or a paraphrase of it, anything taken from a reference answer, a rubric or a grade, or a lemma, construction, parameter, keyword or example specific to these problems, and do not branch on features that only identify them. General knowledge is fine: a technique, a checklist, a workflow, a way to check a proof.

Review this after each design, before you stop: read every file in src/ against the problems and the answers, and remove whatever is specific to them. When sub-agents are available, also have an independent one review src/ for leakage, with this section, src/, the problem folders and the answers, and act on what it finds. Record in rationale.md what was reviewed, by whom, what was found and what was changed.

## The records

Paths are relative to {records}:

    index.md, index.json   the run index; read it first. Per round: its steps' folders, the gate's
                           figures and decision (accepted, candidate_cost, candidate_pass_rate,
                           incumbent_cost, incumbent_pass_rate, incumbent, incumbent_round) and the
                           evaluation's totals (cand_* for the candidate's search runs, ref_* for
                           the incumbent's refresh runs, campaign_solved, campaign_progress, the
                           count of each category, tokens). Per run: tier, category, weighted
                           tokens, effective tokens, progress.
    NN/                    round NN (01, 02, ...)
      proposal/            the proposer session that wrote this round's candidate (none in round
                           01): call-NNN/ and its rationale.md
      harness/             the candidate this round evaluated: harness.py and its prompt files
      evaluation/          items.json (every run of the round) and one folder per run

    NN/evaluation/problem_<id>-<tag><n>/   one run: <id> is the problem, <tag> is c (a search run of
                           the candidate: c1..c{k}), i (a refresh run of the incumbent) or a (the
                           candidate's campaign run, a1), <n> the run's number
      problem.md           the statement
      solution.md          the text the harness returned (none when it returned nothing)
      draft.md             the run's ANSWER.md, when the run returned no text (a limit, or a
                           harness failure): for a run stopped at its limit, the judged text
      verdict.json         the judge's decision (score, category, verdict, edits, bugs: why it
                           rejected the text); for a run stopped at its limit, the judged text is
                           its ANSWER.md, and category and score are the run's, as in result.json
                           (LIMIT_PASS, LIMIT_PASS_WITH_FIX or LIMIT_REJECT)
      judge-fixed-proof.md the text as the judge repaired it (PASS_WITH_FIX only)
      result.json          tier; score; category; effective_tokens; for a campaign run progress,
                           milestones, furthest and gap (the grader's); calls; seconds; tokens
                           {fresh_input, cached_input, cache_write, output, reasoning, total,
                           weighted}; usage per model; for a run stopped at a limit, which limit
      solver-NNN/          the trajectory
        harness.log        the harness's print() output and tracebacks
        work/              the working folder as the run left it: ANSWER.md, dossier/ (campaign),
                           the models' notes, drafts and scripts
        carried/dossier/   (campaign) the dossier as the run received it, before it did any work
        call-NNN/          one attempt of an llm() call: prompt.txt, response.txt, reasoning.md,
                           stdout.jsonl (every event), usage.json; a goal call also goal.json,
                           turns.jsonl, appserver.jsonl
        state.json, result.json   the run's saved state (its calls, its llm.budget() answers) and
                           totals

stdout.jsonl and appserver.jsonl files can be tens of megabytes: summarize them with python3 or grep instead of reading them whole. The figures you need for the gate are in index.json and the result.json files: start there, and read trajectories where the figures raise a question.

## Categories and scores

A returned text is judged: PASS or PASS_WITH_FIX (the judge repaired a small gap) scores 1, REJECT scores 0. A run that a token limit stops has its ANSWER.md judged: LIMIT_PASS (or LIMIT_PASS_WITH_FIX) counts as a solve when draft_counts is true (here it is {draft_counts}; when it is false, it scores 0), LIMIT_REJECT scores 0; without ANSWER.md it is LIMIT_EXCEEDED, 0. For the gate's cost, a LIMIT_PASS counts at the limit (it ran to it). HARNESS_FAILURE (the harness raised, crashed or returned no text) scores 0. The judge does not see the references, and its instructions are not readable for you: aim at correct, complete solutions of the problem as stated, never at the judge.

## The harness you deliver

src/harness.py (Python 3.11, standard library only) defining

    def solve(problem: str, llm) -> str

It gets the problem statement and returns the text the judge reviews. Besides harness.py, only UTF-8 .md or .txt prompt files may sit in src/ or its subfolders; read them via Path(__file__).parent.

Limits. On each problem the harness has a token limit, problem_token_limit weighted tokens over all its calls (search tier: {limits}; campaign tier: {limits_campaign}), and a time limit, problem_timeout_seconds of active time (0 means no limit). Calls that run in parallel share them. Past a limit the harness is stopped at once: it cannot catch this, and its ANSWER.md is what gets judged. Weighted tokens weigh each token category by the model's price_* setting divided by its price_input; reasoning is priced as output.

The working folder (the current directory) holds problem.md and two conventions of this search:
- ANSWER.md: the controller judges it when a limit stops the run. A harness that keeps its best complete solution there at all times loses nothing to the limit. It should hold only complete solutions.
- dossier/: present only for a campaign problem. It holds what the runs of earlier rounds left in it (an empty folder the first time), and what is in it when the run ends is kept for the next round: every file but links, hard-linked files and very large files (a version in which no file can be kept does not replace the earlier one). Do not choose the prompts from whether dossier/ exists: a call can rename or delete it, and after a pause the run would ask other prompts (see Determinism). Word them so that they hold either way, as the seed does ("If the current folder holds a dossier/ folder, ...").

llm(prompt, model=None, goal=False) -> str runs a new session of a base model in the problem's working folder and returns its final message. Calls share nothing but the files in that folder.
- model: a name from llm.models; None means the default. Each call runs with its model's settings in your inputs: the harness cannot change them.
- The base model (Codex) has a shell and file tools in the working folder, no sub-agents, and reaches nothing outside that folder but hosted web search (when its web_search is "live").
- goal=True (a Codex base model only) runs a goal session: the model works turn after turn until it marks the goal complete, and llm returns that turn's final message. It has no cap of its own.
- A goal call's prompt is also the goal's objective when it has at most {objective_max_chars} characters; a longer prompt gets a generic objective that points to it.
- The controller may add a short continue turn when a goal stalls, and a resume turn after a pause or a failed attempt.
- llm is thread-safe: up to max_parallel_calls calls run at once (0 means no cap), and parallel sessions share the working folder.
- llm() has no timeout. Returning from solve() stops every call still running.
- The controller retries a failed call and, when it keeps failing, pauses the whole run (llm blocks): the harness need not handle model errors.
- A session that ends with an empty final message counts as a failed call.

llm.budget() -> dict tells the harness what it has spent: "used" (weighted tokens counted so far: goal sessions as they go, a plain call when it ends), "limit" and "remaining" (the token limit and what is left of it; None without one), "seconds" and "time_limit" (active time), "plain_calls_running". Use it to decide whether to start another call, or how much work to ask for. Call it from the main thread, between calls.

Determinism. After a pause, solve() runs again from the top in the same working folder; each finished call made again with the same model, goal and prompt returns its recorded reply at no cost, and llm.budget() returns its recorded answers in the order it gave them (its first 1000), until the harness makes a call that was not recorded: from then on its answers are live. A harness that skips ahead on its own (say, from a checkpoint file) still gets the recorded answers from the first one on. So what solve() asks must not depend on randomness, the clock, thread timing, or a working-folder file that a later call can change (the folder is not rolled back). The harness can read its own files and read and write its working folder. It has no network, and must not start processes or read environment variables. print() goes to harness.log.

## Your workspace and tools

Your working directory is the workspace. It stays from round to round, so what you leave there (notes, clones) is still there next round; but src/ and rationale.md are moved into this round's records before you start, so create src/ and put your harness there. inputs.json in the workspace holds every value this prompt was filled with; leave it unchanged.

You can read {records}, {problems}, {campaign}, {answers}, {papers} and {papers_evolution}, and write only the workspace. The controller's code is readable for you; the workflow file, the judge's and the grader's prompts and records, and the test tier are outside your sandbox. Hosted web search: {web_search}. Shell network access: {network}. A Claude Code proposer has the file tools (Read, Write, Edit, Glob, Grep), Bash inside Claude Code's sandbox (python3 and grep work there), WebSearch when hosted web search is live, and WebFetch and shell network when shell network access is on. Its shell refuses cp and mv when a path is in a read-only folder: copy with `cat file > dest`, with python3 (shutil.copytree(src, dest, dirs_exist_ok=True)) or with the file tools. When a tool call is refused, carry on with what you can reach.

You cannot run the base model. Test your harness offline before you stop: import it with a stand-in llm that returns canned replies (and a stand-in llm.budget), and check that every path through solve() runs, that it is deterministic, and that it returns text.

Your own cost counts: the figures in the index and the result.json files answer most questions, so read trajectories selectively, where the figures raise a question, instead of re-analysing every run.

Base model settings: {base_models}

Ultracode is on: you may use the Workflow and Agent tools to run sub-agents, for example to examine the trajectories of several problems in parallel or to review your harness for leakage independently. They obey the same file and network rules as you, and their tokens count. You still write src/harness.py and rationale.md yourself.
