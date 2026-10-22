# The baseline seed

`harness.py` gives the model the problem as it is, in one `codex exec` session, with Codex's shell
as its only tool and nothing else in its context. It is a standalone `codex-cli-v1` harness (Python
standard library only) for Codex CLI 0.160.0; `catalog.json` beside it is part of it.

```sh
python harness.py --problem /absolute/problem.md --output /absolute/ANSWER.md \
  --model gpt-6.1-sol --reasoning-effort max [--codex /path/to/codex]
```

The evaluator starts it with exactly these four arguments; `--codex` (default: `codex` on PATH)
selects the executable.

## One run

1. The message is problem.md byte for byte (never stripped), then `"\n\n"` and a time-limit block:
   the time limit in hours, the start (now, UTC, to the second) and the deadline. The limit is
   `MH_TIME_LIMIT_SECONDS` (default 43200 s, 12 hours).
2. One process: `codex exec --json ... --cd . -- -`, the message on stdin, in the output's folder,
   with the given model and effort and these settings:
   - base instructions: one line, `Use the available shell tools to solve the user's task.`
     (`model_instructions_file`), instead of Codex's coding-agent prompt;
   - `model_catalog_json`: `catalog.json`, the metadata Codex gives a model it does not know. The
     model gets exactly two tools, `exec_command` and `write_stdin` (a shell; no patch, plan,
     image, web or agent tools), reasoning summaries `auto`, no verbosity parameter, tool outputs
     truncated to 10,000 bytes and a 272,000-token context (compacted near 244,800 tokens);
     `model_context_window=1050000` is clamped to that;
   - no other context: no AGENTS.md (`project_doc_max_bytes=0`,
     `project_doc_fallback_filenames=[]`), `personality="none"`, no MCP servers, no skills
     instructions, no sub-agents (`agents.enabled=false`), no plan tool;
   - `allow_login_shell=false` (commands run in a non-login shell; the tool has no `login`
     parameter); `--enable shell_tool unified_exec`; `--disable` for every other feature that could
     add a tool, a text or a shell snapshot (`DISABLE`), the goal feature among them;
   - `web_search="disabled"`, `--skip-git-repo-check`.

   The evaluator adds its own pinned settings: no permissions, collaboration-mode or environment
   texts, no sleep or user-input tools (a harness may not set these itself), its sandbox (the
   model's commands get a shell and the toolchain, no network), and the model provider with its
   login. Its compaction limit (the same 244,800 tokens) is only a default: a harness may set
   `model_auto_compact_token_limit` itself.
3. The answer is the model's last message after its last tool call (at `turn.completed`), with any
   `<think>`/`<thought>` block removed and stripped. It is written to the output, atomically, as
   soon as the turn completes with it, before Codex exits: a run stopped from then on (say, at a
   cost cap) still has its answer. The output never holds a partial answer, nor one the
   checkpoint does not record (below).

## Failures

A failed attempt (the turn ends without an answer, Codex exits nonzero, or it reports an error that
no answer comes after) is resumed: `codex exec resume --json ... <session> -- -` with the message
`Continue the interrupted task from where it stopped.` (exactly). An attempt that failed before
Codex opened a session (or whose session Codex never saved) sends the first message again. When,
and how often, depends on what the attempt came to (its `outcome` in `state.json`):

- `provider`: Codex gave up on a request for the provider's or the connection's sake, in its own
  words (`PROVIDER_FAILURE`): the model at capacity, high demand, a rate or usage limit, HTTP 429
  or 5xx after its own retries, a dropped stream, a failed connection, a timeout. They are read in
  its last word on the turn (`turn.failed`; its `Reconnecting...` retries before it do not count)
  or, when the turn did not end, in its error events and stderr error lines; never in what the
  model wrote. Not the model's failure, so it uses no recovery: the wait is 60 seconds, doubled
  for each such failure right before it (one in which the model still gave an item starts the
  count afresh), up to 600 seconds, as long as the next attempt would start within the time limit
  (`MH_TIME_LIMIT_SECONDS`) of the run's active time; then the harness exits 1. The active time
  (`active_seconds` in `state.json`) is the time the harness has run, over all its starts, as the
  evaluator's time limit counts: not the time between a stop and the next start (a pause, however
  long), and not the time block's deadline, which is wall-clock time.
- `no_answer` (the turn completed without an answer), `error` (another error) or `exit` (a nonzero
  exit, no error reported): after 60 seconds, at most 3 times, provider failures in between not
  counted. After the third, the harness exits 1.

The output holds the last answer a turn completed with (`published` in `state.json`) from the
moment it is written. A failure after it (Codex exits nonzero, or reports an error after it) fails
the attempt all the same: the session is resumed as above, the answer stays in the output (a run
stopped meanwhile is judged on it) and a later turn's answer replaces it; a restart writes it again
if the output was deleted. A run that fails exits 1 without an answer of its own (`status`
`failed`); its output, if any, is still that last answer. Except when it is stopped (below), the
harness never kills Codex or interrupts a turn: each process ends by itself.

## Checkpoint and restart

Beside the output, in the hidden folder `.ANSWER.md.harness/`, it keeps `state.json` (the problem's
hash, model, effort and the hash of the output's path: the model's commands can read this folder,
so it holds no path of the machine; the first message, its start and its deadline; the active time,
saved with every change and, while Codex runs, on its events at most once a minute (a pause that
kills the harness loses the time since the last save); the session; the recoveries used; each
attempt: its kind (`start`, `restart`, `recovery`, or `retry` after a provider failure), times,
exit code, outcome, Codex's words for a failure (an absolute path in them as `<path>`) and how many
items the model gave; the answer, and what the output holds; the status, and why a failed run
failed), `events.jsonl` (Codex's JSON events, all attempts), `stderr.log`, and the two files Codex
reads (`instructions.md`, `catalog.json`: Codex may read only paths in the output's folder). The
same command after a pause resumes the session with the same sentence, without counting a recovery
(with no session yet, it sends the first message again, with its original times). A checkpoint with
an answer (complete, or reported before a pause cut Codex's exit short) rewrites the output without
a call; a failed one exits 1 again; a checkpoint of another problem, model or output is refused,
and so is an output that is not what the checkpoint published. Ctrl-C or SIGTERM sends Codex SIGINT
(it ends the turn as interrupted and keeps the session), waits up to 60 seconds, keeps the
checkpoint and exits 130.

`MH_TOKEN_LIMIT`, `MH_TIME_LIMIT_SECONDS` and `MH_TOKEN_WEIGHTS`, when set, are recorded in
`state.json`; apart from the time block and the time limit for provider failures, the harness
does not budget itself.

## request_probe.py

An offline check of what the model receives: it runs this harness against the real Codex and a
local mock Responses server (a dummy key, one canned reply, no network), records the request body
and checks it: the one-line instructions, exactly one user message equal to the message, the tools
`exec_command` and `write_stdin`, reasoning `{effort, summary: auto}`, no `text.verbosity`,
`parallel_tool_calls` true. It makes one attempt: a failure is reported, not retried. With
`--runner DIR --workflow FILE` it launches Codex as the evaluator builds the command (and reports
whether the evaluator's policy accepts the harness's arguments); then every check passes. Without
them, Codex also sends its permissions text, its environment context and a `request_user_input`
tool, which the evaluator's settings remove. See `python request_probe.py --help`.
