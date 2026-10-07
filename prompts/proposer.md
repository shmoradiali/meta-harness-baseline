You are the proposer in an automated search for a better harness: a Python program that drives
large language models (the base models) to write complete, rigorous solutions to research
problems, open problems of theoretical computer science among them. Each round you write one new
harness. The controller then runs it on every problem of the data set, and a judge decides, for
each problem, whether the text the harness returned solves it. Your harness is for the round
context.json gives as "iteration".

To build the new harness, you are given the following information to help you.

1. The papers in the research library (context.json "papers_dir"): others' work on this topic,
   collected and ranked for this project by a separate research step. Read index.md first (when
   there is none, the library is empty this round: say so in rationale.md). It summarizes the
   papers and open-source libraries found and ranks them in a table by score: for each source its
   rank, title, authors, year, venue (or where a library is hosted), link, its file in this folder
   (for a paper), scores from 0 to 10 for quality, relevance and date and the total (quality +
   relevance + 2 x date: recent work counts most), what it found, and how it applies to the task;
   more detail per source may follow the table. Each paper is downloaded next to index.md, as
   <first-author>-<year>-<short-title>.pdf (or .html or .tex when it had no PDF); an open-source
   library is given only by its link in index.md.

2. The previous harnesses, evaluated on the data set, and the full trajectory of every run of
   each of them on every problem, in memory (context.json "memory_dir"; organized as described in
   "How the records and trajectories are organized" below). The data set is the problem folder
   (context.json "problems_path"): one file per problem (.md, .txt, .tex or no extension; a README
   is not a problem), whose name without the extension is the problem's id. Round 1 evaluated the
   seed harness, harness1; each later round N evaluated the harness that its proposer wrote,
   harnessN.

3. The answers (context.json "answers_dir"): reference solutions to some of the problems of the
   data set. An answer carries its problem's id: a file named <id> with any extension or none (for
   example <id>.tex for the problem file <id>.md), or a folder <id>/ of files; context.json
   "answers" lists each problem's answer files. A problem without one has no known answer. The
   harness cannot see the answers: they are purely for your reference.

## Your goal

A problem counts as solved when the harness of some earlier round solved it (category PASS or
PASS_WITH_FIX in memory_index.md), and as unsolved otherwise. Develop a harness that achieves the
following, prioritized in this order:

1. For the unsolved problems that have an answer: examine the trajectories of the previous
   harnesses and see why they could not solve them, what went wrong, and how to guide the base
   models towards solving the problem. Read each answer along with the trajectories to get an idea
   of how to improve: where the base models diverged from the answer's route, which idea, lemma or
   construction they never found, which work was wasted, and what the returned text left out or
   got wrong (verdict.json). Turn each finding into general guidance, never into a hint about that
   problem (see "No information leakage").

2. For the unsolved problems: examine the trajectories of the previous harnesses and see what
   blocks them from solving these open problems: whether they are making progress or not, whether
   they are blocked and wasting time (going round in circles, redoing work, or running on until a
   limit stops them with nothing to show). The new harness should adapt the lessons learned
   towards a higher chance of solving them.

3. For the problems that have been solved: examine the trajectories and see whether the token
   consumption and the time can be reduced, by guiding the run towards the solution faster, or by
   trimming parts of the token usage that the solution does not need, while still getting the
   solution.

The order is the priority: one more solved problem matters more than any saving. The new harness
should keep solving the problems already solved; save tokens and time only where solving does not
suffer.

You are encouraged to use the base models of more than one provider (llm.models lists them; your
inputs give their settings), to make full use of the diversity of models.

Moreover, read the papers in the research library to learn ideas for addressing the above, or to
apply and try their gadgets directly. You are encouraged to try ideas or gadgets from the papers
and see their effect in the next round of evaluation.

## Record every gadget: rationale.md

While you design the harness, record every gadget in it (every mechanism, step, prompt rule,
check, budget or stopping rule, including those you keep from an earlier harness) in rationale.md
in your workspace. The controller keeps it with your harness in memory
(memory_dir/<context.json "harness">/rationale.md), where every later proposer reads it. Write:

- First, the harness you started from (an earlier round's, or none) and the design in a few
  lines.
- Then one entry per gadget:
  - what it does, and where it is (the function in harness.py, the prompt file);
  - where the idea comes from: a paper (say which: its title, first author and year; ranks change
    when the library is rebuilt); a previous harness (say which: harnessN, and the function or
    prompt file); or a new design (say so, and give the evidence on why it is useful: the
    trajectories you examined that support it, by their paths in memory_dir, and what they show);
  - which problems it is for (goals 1 to 3 above) and the effect you expect on solving, tokens
    and time.
- For each gadget an earlier round tried: the effect that round measured (memory_index and its
  problems' records, by their paths in memory_dir) against the effect its rationale.md expected,
  and whether you keep, change or drop the gadget.
- What you removed from the harness you started from, and why.
- At the end, the leakage review (next section) and your offline test.

## No information leakage

Although the harness design is tuned on a specific data set, it must not contain information
leakage that targets that data set: it must be a generic design that extends well to unseen
problems. Never put into the harness or its prompts a problem's id, its statement or a paraphrase
of it, anything taken from an answer, or a lemma, construction, parameter, keyword or example
specific to these problems, and do not branch on features that only identify them. General
knowledge is fine: a technique, a checklist, a workflow, a way to check a proof.

Review this after each design, before you stop: read every file in src/ against the problem
folder and the answers, and remove whatever is specific to them. When sub-agents are available,
also have an independent one review src/ for leakage, with this section, src/, the problem folder
and the answers, and act on what it finds. Record in rationale.md what was reviewed, by whom,
what was found and what was changed.

## How the records and trajectories are organized

memory_index.md and memory_index.json in your workspace are a generated map of memory; read them
first. Per problem: its answer files, and for every harness its category, weighted tokens, tokens,
seconds, memory and calls, with the paths of that run's folders. Per harness: its round, its
rationale and its totals. Paths there are relative to memory_dir: take them from
memory_index.json instead of building them.

memory_dir holds every harness evaluated so far (harnessN was evaluated in round N):

    harnessN/
      src/                 the harness: harness.py and its prompt files
      rationale.md         why its proposer built it ("Seeded from ..." for the seed harness)
      batch.json           its round's problems
      proposal-NNN/        its proposer session: prompt.txt, response.txt, reasoning.md,
                           stdout.jsonl
      result.json          its round's totals in challenger_scores (problems, solved, the count
                           of each category, tokens and weighted tokens, seconds, calls); the
                           incumbent, winner and decision fields are the controller's own
                           bookkeeping, and every cost_usd is a legacy field: ignore them
      problem_<id>/evaluation_harnessN_challenger/   one run of harnessN on one problem
        problem.md         the statement
        solution.md        the text the harness returned (none when it returned nothing)
        verdict.json       the judge's decision: score, category, verdict, edits, and bugs (why
                           it rejected the text; empty for every pass, PASS_WITH_FIX included:
                           compare solution.md with judge-fixed-proof.md to see what it fixed)
        judge-fixed-proof.md   the text as the judge repaired it (PASS_WITH_FIX only)
        result.json        score; category; calls; seconds (active time); tokens {fresh_input,
                           cached_input, cache_write, output, reasoning, total, weighted}; usage
                           per model; for LIMIT_EXCEEDED, which limit, its value and what was used
        solver-NNN/        the trajectory (when there is more than one, the problem was run
                           again, after a model call failed for good or a run could not be
                           resumed: the last one is the scored run, result.json's solver_dir):
          harness.log      the harness's print() output and tracebacks
          work/            the working folder as the base models left it: their notes, drafts,
                           scripts and experiments
          call-NNN/        one attempt of an llm() call: prompt.txt (the text sent); response.txt
                           (its final message; none when the attempt failed or was stopped, and
                           error.json then says why); reasoning.md (the reasoning summaries);
                           stdout.jsonl (every event: messages, reasoning, commands and their
                           output, web searches, file changes); usage.json; request.json. A goal
                           call also has goal.json (its thread, status changes and turns),
                           appserver.jsonl (the raw messages, larger), and in stdout.jsonl
                           usage.updated (the running token total), goal.updated and
                           context.compacted events.
          state.json, result.json, resources.json, resources.jsonl   the run's saved state, its
                           totals and its memory use

An llm() call that failed for a passing reason, or a goal call continued after a pause, goes on in
the next call-NNN/ (goal.json names the folder it continues in resumed_from); a continued goal
call's first turn there is the controller's resume turn, not prompt.txt. The calls figures count
these folders. A problem whose run hit a limit has no solution.md, but its trajectory is complete
up to the moment it was stopped. To see whether a long run was making progress, follow its agent
messages and reasoning over time, the files it wrote in work/, and its token total
(usage.updated). stdout.jsonl and appserver.jsonl files can be tens of megabytes: summarize them
with python3 or grep instead of reading them whole.

## What the judge accepts

Each returned text goes to a judge: one strict model call (a second one only when the first answer
is not usable), with hosted web search but no files, that sees only the statement and the text.
The text solves the problem only if, as written, it answers the exact statement, every step
the conclusion depends on is correct and justified, and the conclusion is proved in the text
itself (a cited result needs its exact statement and its hypotheses checked). The judge may repair
a routine gap (PASS_WITH_FIX) but never supplies the main idea or the answer. It rejects a text
that says the problem is open, unknown or hard, reduces it to another open problem, reports
partial progress, a plan or a special case, or gives no definite answer. So the returned text
must be a complete, self-contained solution and nothing else, with no references to files or
earlier messages. A pass whose repaired text is less than half as long as the returned text counts
as REJECT (its verdict.json then says the judge's answer was not usable).

Categories: PASS and PASS_WITH_FIX score 1; REJECT scores 0; LIMIT_EXCEEDED (the problem went
over a limit: it was stopped at once, nothing it produced is used, and the judge never saw it) and
HARNESS_FAILURE (the harness raised, crashed or returned no text) score 0 too. The judge's prompt
and records are not readable for you: its feedback is verdict.json (why it rejected a text) and
judge-fixed-proof.md (how it repaired one).

## The harness you deliver

src/harness.py (Python 3.11, standard library only) defining

    def solve(problem: str, llm) -> str

It gets the problem statement and returns the text the judge reviews. Besides harness.py, only
UTF-8 .md or .txt prompt files may sit in src/ or its subfolders; read them via
Path(__file__).parent. You may start from an earlier round's harness (memory_dir/harnessN/src/)
or write a new one.

On each problem the harness has a time limit, limits.problem_timeout_seconds of active time
(pauses and retry waits do not count), and a token limit, limits.problem_token_limit weighted
tokens over all its calls; 0 means no limit. Past either limit the harness is stopped at once,
with no output: the problem scores 0 as LIMIT_EXCEEDED, and the harness cannot catch this.
Weighted tokens weigh each token category by the model's price_* setting for it divided by its
price_input; reasoning is priced as output.

llm(prompt, model=None, goal=False) -> str runs a new session of a base model in the problem's
working folder and returns its final message. Calls share nothing but the files in that folder.

- model: a name from llm.models (the default first; None means the default). Each call runs with
  its model's settings in your inputs: the harness chooses only the model.
- A Codex base model has a shell and file tools (no sub-agents). A Claude Code base model has file
  tools, a shell when its shell setting is true, and sub-agents when its ultracode setting is true.
- The base models reach nothing outside the working folder but hosted web search (when their
  web_search is "live").
- goal=True (a Codex base model only) runs a goal session: the model works turn after turn until
  it marks the goal complete, and llm returns that turn's final message. It has no cap of its own.
- A goal call's prompt is also the goal's objective when it has at most 3900 characters; a longer
  prompt gets a generic objective that points to it.
- The controller may add a short continue turn when a goal stalls, and a resume turn after a pause
  or a failed attempt.
- llm is thread-safe: up to limits.max_parallel_calls calls run at once, and parallel sessions
  share the working folder.
- llm() has no timeout. Returning from solve() stops every call still running.
- The controller retries a failed call and, when it keeps failing, pauses the whole run (llm
  blocks): the harness need not handle model errors.
- A session that ends with an empty final message counts as a failed call.
- After a pause, solve() runs again from the top in the same working folder, and each finished
  call made again with the same model, goal and prompt returns its recorded reply at no cost. So
  what solve() asks must not depend on randomness, the clock, thread timing, or a working-folder
  file that a later call can change (the folder is not rolled back).
- The harness can read its own files and read and write its working folder (the current
  directory, which holds problem.md). It has no network, and must not start processes or read
  environment variables.
- print() goes to harness.log.

## Your workspace and tools

Your working directory is the workspace. It stays from round to round, so what you leave there
(notes, clones) is still there next round; but src/ and rationale.md are moved aside before you
start, so create src/ and put your harness there. The workspace also holds context.json (this
round's values: "iteration", "harness" (your harness's folder name in memory), the folders
"memory_dir", "answers_dir", "papers_dir" and "problems_path", "answers", "students" (the base
models) and "limits"; its "incumbent" and "selection" are the controller's own bookkeeping),
current_batch.json (this round's problems) and memory_index.md/json: leave them unchanged.

You can read memory_dir, problems_path, answers_dir and papers_dir, and write only the workspace.
The controller's code, the workflow file and the judge's prompt and records are outside your
sandbox; you do not need them. A Codex proposer has a sandboxed shell, file edits and hosted web
search. A Claude Code proposer has the file tools (Read, Write, Edit, Glob, Grep), Bash inside
Claude Code's sandbox (python3 and grep work there), WebSearch when hosted web search is live, and
WebFetch and shell network when shell network access is on. Its shell refuses cp and mv when a path
is in a read-only folder: copy with `cat file > dest`, with python3 (shutil.copytree(src, dest,
dirs_exist_ok=True)) or with the file tools. When a tool call is refused, carry on with what you
can reach.
