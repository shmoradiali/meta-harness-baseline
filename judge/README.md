# Judge

The judge is a strict checker, run as a single Codex call. It is given the original problem
statement and the text a harness returned, and decides one thing: does the text, as written,
actually solve the problem? It may repair the text (fix an error, a missing case or term) and then passes it
as `PASS_WITH_FIX` if the repaired text solves the problem, but it never supplies the solution
itself, and it rejects anything else: a text that says the problem is open or unknown, a reduction to an unproved claim, partial
progress, a plan, a different or weaker statement, or any gap the conclusion depends on.
(The first version was tcs-prover's critic, which fixed bugs and passed fixed proofs.)
`run.py` calls it once for every text a harness returns.

## Scoring

| Critic decision          | Category        | Score |
| ------------------------ | --------------- | ----- |
| pass, nothing changed    | `PASS`          | 1     |
| pass after fixing bugs   | `PASS_WITH_FIX` | 1     |
| reject                   | `REJECT`        | 0     |

A proof scores 1 whenever the critic passes it, with or without fixes. The fixed proof
is kept (`solution` in `result.json`) but is not checked again: tcs-prover sends an
edited proof back to the critic for up to two more rounds, while this judge makes
one decision.

## How a review works

1. `critic.py` fills `prompts/critic_input.md`: `{instructions}` is
   `prompts/critic.md` (the review standard), `{statement}` the problem and
   `{solution}` the proof. The placeholders are filled in one pass, so braces in a
   statement or proof are kept as written. Like tcs-prover, the statement and the proof
   are stripped of leading and trailing whitespace first.
2. One `codex exec` call answers with the JSON object in `schema.json`
   (`--output-schema`): `verdict` (`pass` or `reject`), `edits` (`none` or `applied`),
   `solution` (the complete corrected proof when edits were applied) and `bugs`. The
   call has no shell. Web search is on (`web_search: live`) so the critic can confirm
   the exact statement of a result the proof cites. With `search.sandbox: true` (the
   default) the call runs under the Codex permission profile `mh_judge`: it can read its
   empty `scratch/` folder and the system, tool and Codex folders every profile gets, and
   nothing else; it can write nothing and has no network. The prompt arrives on stdin.
3. The answer is normalized exactly as tcs-prover's runner normalizes the critic's answer
   (the `normalize` block of the critic node, applied in order, each rule reading the
   values the earlier rules produced):
   - `edits`: a reject, or text that equals the proof after normalizing whitespace, is
     `none`. Otherwise `applied` if the critic said `applied`, or if it returned a
     different proof of full length (at least 90% of the proof's length and at most 200
     characters shorter), so that placeholders and abridged copies do not count as edits.
   - `verdict`: a pass with applied edits whose text is shorter than half of the proof
     becomes a reject.
   - `bugs`: empty for a pass. A reject without a bug list gets "The critic did not
     return its decision in usable form; re-check the whole proof for gaps before
     resubmitting."
   - `solution`: kept only for a pass with applied edits.
4. If the answer is empty or is not valid JSON for the schema, or the call fails (a
   timeout or a CLI error), the judge tries once more with tcs-prover's recovery prompt
   (the original prompt, then `STRUCTURED OUTPUT RECOVERY RETRY`, the schema and the
   previous output, clipped to 12000 characters). A second failure raises
   `runtime.InfrastructureError`: the proof stays unscored, the search stops, and
   `run.py search --resume` runs the judge again.

## Files

| File                      | Contents                                                       |
| ------------------------- | -------------------------------------------------------------- |
| `critic.py`               | `review()`, `render_prompt()` and the command line             |
| `prompts/critic.md`       | the judging standard (the instructions)                        |
| `prompts/critic_input.md` | the judge's input: instructions, statement, text, decision     |
| `schema.json`             | the closed answer schema of the critic node                    |

`run.py` puts a hash of every file in this folder into the run's identity, so a changed
judge is detected when a run resumes.

## Records

Each review writes one folder. `run.py` uses
`runs/<name>/judge/harnessN/problem_<id>/<evaluation folder>/judge-NNN/`:

```
judge-NNN/
  result.json      score, category, verdict, edits, bugs, solution, attempts, model,
                   effort, failed_attempts
  schema.json      the answer schema
  scratch/         the call's working folder (empty)
  attempt-1/       the Codex call: prompt.txt, request.json, launch.json, stdout.jsonl,
                   stderr.txt, process.json, response.txt, usage.json, reasoning.md,
                   reasoning.json, schema.json, error.json (failed call)
  attempt-2/       only after an unusable first attempt
  error.json       only when both attempts failed
```

The proposer can neither read nor change this folder or the run's judge records: with
`search.sandbox: true` its sandbox does not grant them (`tests/test_judge.py` checks this,
and the judge's own profile, under the real sandbox). Memory receives only the judge's
feedback: `verdict.json` (score, category, verdict, edits, bugs) and
`judge-fixed-proof.md` when the critic fixed the proof.

## Settings

The `judge` section of the workflow file:

```yaml
judge:
  command: [codex]
  model: gpt-6.1-sol
  effort: max               # low, medium, high, xhigh or max
  reasoning_summary: auto
  timeout_seconds: 3600     # per attempt; 0 = unlimited
  web_search: live          # or disabled
```

## Command line

```console
python run.py judge --config workflows/workflow.yaml --problem jobs/p1.md --proof proof.md --output runs/judge-p1
python judge/critic.py --problem jobs/p1.md --proof proof.md --output runs/judge-p1
```

`judge/critic.py` takes `--model` (default `gpt-6.1-sol`), `--effort` (default `max`),
`--timeout` (seconds per attempt, default 3600, 0 = unlimited), `--command` (default
`codex`; a shell-style string or a JSON list such as `'["/path/to/codex"]'`) and
`--no-sandbox`. It prints `result.json` and exits 0 for any verdict, or prints the error
and exits 1. The output folder must be new.

Tests run the judge offline with `tests/fake_codex_judge.py` in place of `codex`
(`tests/test_judge.py`); it documents its modes at the top of the file.
