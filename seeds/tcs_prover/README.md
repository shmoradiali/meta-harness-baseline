# tcs_prover seed harness

The harness that round 1 evaluates when `search.seed_harness` points here. It is the AUTHOR node of
tcs-prover (commit cac2744: `workflows/author_critic_cheap.yaml`, node `author`, run by
`goal_session` in `workflow_runner.py`), ported to `solve(problem, llm)`. tcs-prover's CRITIC node
is this project's judge (`judge/`), so the harness has no critic of its own: it returns the author's
proof, and the judge reviews it once.

## The loop

Every `llm(prompt)` call is a fresh session of the default student in the episode's working folder,
which all calls share. The author's memory from turn to turn is what it writes there:
`PROOF_STATE.md` and `LEMMAS.md` (rule 4 of the author prompt).

1. Turn 1 sends `author.md` with the statement in place of `[STATEMENT]`.
2. Every later turn sends `author.md` without its closing `STATEMENT:` block, then `compaction.md`
   (its `{statement}` carries the statement), then `continuation.md`, then any controller note.
   Every author prompt contains the statement exactly once.
3. The first line with text in the author's reply decides what happens next (case, surrounding
   whitespace and markdown marks such as `**`, `` ` ``, `#` and `>` are ignored):
   - `STATUS: COMPLETE`: the rest of the reply is the proof. The harness writes it to
     `saved-candidate.md` and returns it.
   - `STATUS: SUBAGENT`: the harness makes one more `llm()` call with `subagent.md`, the text of
     `SUBAGENT_BRIEF.md` in place of `[BRIEF]`; deletes the brief (a later request needs a new one);
     writes the reply to `SUBAGENT_REPORT.md`; and ends the next author prompt with a note that the
     report is there. When the brief is missing or empty, or `MAX_SUBAGENTS` subagents have already
     run, no subagent runs and the note says why. A request on the last author turn is ignored,
     because no turn would read the report.
   - `STATUS: CONTINUE`, no status line, or `STATUS: COMPLETE` with nothing after it: the next turn.
4. After `MAX_AUTHOR_TURNS` author turns, or when `llm()` raises `RuntimeError` (the runtime's call
   limit), the harness returns `saved-candidate.md` when it has text, else the last author reply
   that has text besides its status line, else a one-line "no proof" message. It always returns a
   non-empty string; a missing prompt file or marker raises before the first call.

The harness prints one line per author turn and per subagent (the runtime keeps them in
`solver-NNN/harness.log`). It writes only in the working folder, which the runtime copies to
`solver-NNN/work/`; every call's prompt and reply are in `solver-NNN/call-NNN/`.

## Files

| File | Role | Source in tcs-prover |
| --- | --- | --- |
| `harness.py` | the loop above; standard library only | `goal_session` |
| `author.md` | turn 1 in full; the rules of every later turn | prompt `author`, edited (below) |
| `compaction.md` | re-entry of every later turn, with the statement | prompt `compaction`, verbatim |
| `continuation.md` | the instruction of every later turn | prompt `continuation`, verbatim |
| `subagent.md` | the subagent's prompt around the author's brief | rule 6 of `author`, `subagent_compaction` |
| `repair.md` | repair after a critic rejection; the seed never sends it | prompt `repair`, edited (below) |

`repair.md` is kept for an evolved harness that adds a self-check: write the rejected proof to
`saved-candidate.md`, then send a later-turn prompt with `repair.md` (its `{bugs}` replaced by the
bug list) in place of `continuation.md`.

## Mapping from tcs-prover

| tcs-prover author node | Here |
| --- | --- |
| One persistent goal thread (`codex app-server`, goal mode) that keeps its own reasoning between turns | One fresh session per `llm()` call; only the working folder persists |
| `author` prompt, sent once, with the statement at `[STATEMENT]` | `author.md`: in full on turn 1, its rules again on every later turn |
| `goal` objective; done when the author calls `update_goal` with status `complete` and gives the proof as the final message of that turn | Not sent: a fresh session has no goal mode. Done when the final message starts with `STATUS: COMPLETE` (rule 7); the loop keeps the objective by re-sending the rules and the statement |
| `continuation`, steered into each turn the goal loop reopens | `continuation.md`, in every later turn |
| `checkpoint`, steered once per context window when the input reaches 80K tokens | No steer can reach a running call. Rule 4 asks for the checkpoint (LEMMAS.md, PROOF_STATE.md, stall count) before ending any turn without a complete proof, and for each result to be recorded as soon as it is established |
| `compaction`, steered with the statement after each context compaction | `compaction.md`, in every later turn (each starts from an empty context). Within one call the student still compacts at its `compact_tokens` (150K by default, as in tcs-prover) and keeps the prompt, because Codex compaction keeps user messages |
| A subagent through `spawn_agent` (`fork_turns` none, brief of at most 8 KB, one at a time, `wait_agent`, 40-call cap), only when the missing step is stalled | The brief in `SUBAGENT_BRIEF.md` and `STATUS: SUBAGENT`; the harness runs one `llm()` call on `subagent.md` and the brief between author turns and saves the reply in `SUBAGENT_REPORT.md`; at most `MAX_SUBAGENTS` per problem |
| `subagent_compaction`, steered into a compacted subagent | A standing sentence in `subagent.md` |
| `repair`, after a critic rejection | `repair.md`, not sent by the seed |
| `resume`, after a pause | Not needed: every later turn already resumes from the files (the rules, then `compaction.md`: read PROOF_STATE.md once and continue from its next action) |
| The critic node after the author | The run's judge, once, on the returned proof |
| Time budget, token meter, quota pause, 6 web actions per hour | `MAX_AUTHOR_TURNS`, plus the runtime's `max_calls` and `problem_timeout_seconds`; rule 3 still restricts web search, but nothing counts it |

## Prompt edits

Everything not listed here is tcs-prover's text, byte for byte. `compaction.md` and
`continuation.md` are verbatim.

`author.md`:

1. Rule 4, first sentence. Old: "Your conversation does not survive context compaction; two files
   in the working directory do." New: "Your conversation does not survive context compaction or the
   end of a turn (every turn is a fresh session); two files in the working directory do."
2. Rule 4, the checkpoint, which nobody requests any more. Old: "When asked for a checkpoint, first
   append to LEMMAS.md". New: "Before you end a turn without a complete proof, make a checkpoint:
   first append to LEMMAS.md".
3. Rule 4, the end. Old: "keeping every recorded result unless you found it wrong. After a
   checkpoint, compaction can come at any moment: record each further non-routine result as soon as
   you establish it, in the same command as your next computation." New: "keeping every recorded
   result unless you found it wrong, and add 1 to the stall count if the missing step has not moved
   since the last checkpoint, otherwise set it to 0. Then end the turn with a message whose first
   line is exactly STATUS: CONTINUE and whose second line names the single missing step and your
   next move. Your session can be compacted or ended at any moment: record each non-routine result
   as soon as you establish it, in the same command as your next computation." The stall-count
   clause comes from tcs-prover's `checkpoint` prompt; its "at 2, apply rules 5 and 6" is carried by
   `continuation.md`, which every later turn sends.
4. Rule 6, the request. Old: "spawn one fresh subagent with fork_turns "none" and a self-contained
   brief of at most 8 KB:". New: "request one fresh subagent by writing a self-contained brief of at
   most 8 KB to SUBAGENT_BRIEF.md:". The brief's contents and the "Tell it ..." sentence are
   unchanged.
5. Rule 6, waiting and the report. Old: "At most one subagent at a time; it reports once and stops.
   Keep working meanwhile; when you have nothing else to do, call wait_agent with timeout_ms
   1800000, at most twice per subagent. Its report is a candidate, not verified mathematics, and it
   does not survive compaction:". New: "Then make your checkpoint (rule 4) and end the turn with
   STATUS: SUBAGENT as the first line in place of STATUS: CONTINUE. The controller then runs one
   fresh subagent on the brief alone; it reports once and stops, and your next turn finds its report
   in SUBAGENT_REPORT.md. Its report is a candidate, not verified mathematics, and the next report
   replaces it:".
6. Rule 7, completion. Old: "Then call update_goal with status "complete" and give the proof,
   written once, as the final message of that same turn: the controller takes only that message, so
   never end that turn by pointing to an earlier one." New: "Then give the proof, written once, as
   the final message of that same turn, after a first line that is exactly STATUS: COMPLETE; the
   controller takes only that message, so never end that turn by pointing to an earlier one or to a
   file."

`repair.md`:

1. `{candidate_file}` becomes `saved-candidate.md` (tcs-prover passed the absolute path of the same
   file).
2. `{candidate_note}` becomes "is not in this conversation; read it before revising" (tcs-prover's
   text for a candidate that is not in the conversation; a fresh session never holds it).
3. Old: "finish as rule 7 says: call update_goal with status "complete" and give the complete
   revised proof as the final message of that turn." New: "finish as rule 7 says: give the complete
   revised proof as the final message of that turn, after a first line that is exactly STATUS:
   COMPLETE." `{bugs}` stays a placeholder.

`subagent.md` is new. It carries rule 6's framing (the brief is self-contained; the author's framing
may be wrong, and a failed form does not rule out its family; return a complete argument for the
step, or for a weaker step that suffices, or a precise obstruction) and `subagent_compaction`
("finish only that task, report once, and stop"; restate the task in one line after a compaction).

`goal`, `checkpoint` and `resume` have no file; the mapping table says where each went.

## What differs from tcs-prover

- No persistent thread. A tcs-prover author keeps its reasoning between turns until a compaction;
  here every turn starts from the files alone, so the end-of-turn checkpoint carries everything.
- No checkpoint at 80K input tokens, because a running call cannot be steered.
- Subagents run between author turns, one at a time: the author does not keep working while a
  subagent runs, and at most `MAX_SUBAGENTS` run per problem.
- No critic inside the harness and no repair round: the judge is tcs-prover's critic and reviews the
  returned proof once.
- A turn budget (`MAX_AUTHOR_TURNS`) replaces tcs-prover's time budget.
- Model and effort: the seed calls `llm(prompt)`, the default student (gpt-6.1-sol in the
  shipped workflow, at the configured effort, `max` by default). tcs-prover's cheap workflow sent
  `xhigh` for Astra selected at Ultra (its `ultra_effort` option; `codex debug models` lists
  `multi_agent_reasoning_effort: xhigh` for gpt-6-astra).

## Changing it

`MAX_AUTHOR_TURNS` and `MAX_SUBAGENTS` are at the top of `harness.py`. The seed uses only
`llm(prompt)`. The runtime also accepts `llm(prompt, model=..., effort=...)` (`llm.models` lists the
model names, default first), runs up to `limits.max_parallel_calls` calls at once from threads, and
raises `RuntimeError("Target call limit exceeded")` at the call limit.
