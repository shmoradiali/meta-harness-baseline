# The baseline seed

`harness.py` gives the model the problem as it is, in one `codex exec` session, with Codex's shell
as its only tool and nothing else in its context. It is a standalone `codex-cli-v1` harness (Python
standard library only) for Codex CLI 0.160.0; `catalog.json` beside it is part of it.

```sh
python harness.py --problem /absolute/problem.md --output /absolute/ANSWER.md \
  --model gpt-6.1-sol --reasoning-effort max [--codex /path/to/codex]
```

The evaluator starts it with exactly these four arguments; `--codex` (default: `codex` on PATH)
selects the executable. It exits 0 once the output holds its answer, 130 when it is stopped
(below), and 1 without a call when it cannot start: no Codex, an empty problem, or a checkpoint
it refuses.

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
   - none of Codex's own texts: no permissions text (`include_permissions_instructions=false`), no
     collaboration-mode text (`include_collaboration_mode_instructions=false`) and no environment
     context (`include_environment_context=false`; it would tell the model the working folder,
     the shell, the date and the time zone);
   - no `request_user_input` tool (`tools.experimental_request_user_input.enabled=false`); the
     catalog already leaves out the sleep tool;
   - `allow_login_shell=false` (commands run in a non-login shell; the tool has no `login`
     parameter); `--enable shell_tool unified_exec`; `--disable` for every other feature that could
     add a tool, a text or a shell snapshot (`DISABLE`), the goal feature among them;
   - `web_search="disabled"`, `--skip-git-repo-check`.

   These are the harness's own choices; of them the evaluator fixes only web search (off, whatever
   a harness asks). It adds its sandbox (the model's commands get a shell and the toolchain, no
   network) and the model provider with its login. Its compaction limit (the same 244,800 tokens)
   is only a default: a harness may set `model_auto_compact_token_limit` itself.
3. The answer is the model's last message after its last tool call (at `turn.completed`), with any
   `<think>`/`<thought>` block removed and stripped. It is written to the output, atomically, as
   soon as the turn completes with it, before Codex exits: a run stopped from then on (say, at a
   cost cap) still has its answer. The output never holds a partial answer, nor one the
   checkpoint does not record (below).

## Failures

An attempt fails when its turn ends without an answer, when Codex exits nonzero, or when Codex
reports an error that no answer comes after. The next attempt starts 60 seconds later and resumes
the session: `codex exec resume --json ... <session> -- -` with the message
`Continue the interrupted task from where it stopped.` (exactly). An attempt that failed before
Codex opened a session (or whose session Codex never saved) sends the first message again instead.
What an attempt came to is its `outcome` in `state.json`:

- `provider`: Codex gave up on a request for the provider's or the connection's sake, in its own
  words (`PROVIDER_FAILURE`): the model at capacity, high demand, a rate or usage limit, HTTP 429
  or 5xx after its own retries, a dropped stream, a failed connection, a timeout. They are read in
  its last word on the turn (`turn.failed`; its `Reconnecting...` retries before it do not count)
  or, when the turn did not end, in its error events and stderr error lines; never in what the
  model wrote. This is not the model's failure, so it uses no recovery.
- `no_answer` (the turn completed without an answer), `error` (another error) or `exit` (a nonzero
  exit, no error reported): each of these uses a recovery.

Recoveries are counted in a row. The count starts afresh after any attempt in which the model made
progress (`progress` in the attempt's record): its turn completed, or the model gave at least one
item (a reasoning summary, a message or a command), so the provider answered the model at least
once. This holds for a provider failure too, although it uses no recovery itself. A problem that
asks for its final answer in `\boxed{}` gets 3 in a row; any other problem (a proof, say) gets
10 in a row (`recovery_limit` in `state.json`). When a failure finds none left, the problem starts
again in a fresh session: a new `codex exec` with the first message, byte for byte (the time block
keeps the run's original start and deadline, as the time limit still counts from the run's start),
and the count starts again from 0. The files the model wrote in the output's folder stay. There is
no limit on fresh sessions.

The harness never gives up on a problem by itself, whatever its time block says: a failure that
never goes away (say, Codex cannot start) is retried every 60 seconds, in fresh sessions, until the
evaluator stops the run at its time limit (`MH_TIME_LIMIT_SECONDS`, of the run's active time). The
active time (`active_seconds` in `state.json`, recorded only) is the time the harness has run, over
all its starts, as the evaluator's time limit counts: not the time between a stop and the next
start (a pause, however long), and not the time block's deadline, which is wall-clock time.

The output holds the last answer a turn completed with (`published` in `state.json`) from the
moment it is written. A failure after it (Codex exits nonzero, or reports an error after it) fails
the attempt all the same: the attempts go on as above, the answer stays in the output (a run
stopped meanwhile is judged on it) and a later turn's answer, in the same session or a fresh one,
replaces it; a restart writes it again if the output was deleted. Except when it is stopped
(below), the harness never kills Codex or interrupts a turn: each process ends by itself.

## Checkpoint and restart

Beside the output, in the hidden folder `.ANSWER.md.harness/`, it keeps `state.json` (the problem's
hash, model, effort and the hash of the output's path: the model's commands can read this folder,
so it holds no path of the machine; the first message, its start and its deadline; the active time,
saved with every change and, while Codex runs, on its events at most once a minute (a pause that
kills the harness loses the time since the last save); the current session, and every session the
run opened (`sessions`); the recoveries in a row and the problem's `recovery_limit`; each attempt:
its kind (`start`, `restart`, `recovery`, `retry` after a provider failure, or `fresh` for the
first attempt of a fresh session), times, exit code, outcome, Codex's words for a failure (an
absolute path in them as `<path>`), how many items the model gave and whether it made progress;
the answer, and what the output holds; the status), `events.jsonl` (Codex's JSON events, all
attempts), `stderr.log`, and the two files Codex reads (`instructions.md`, `catalog.json`: Codex
may read only paths in the output's folder). The same command after a pause resumes the session
with the same sentence, without counting a recovery (with no session, it sends the first message
again, with its original times). A checkpoint with an answer (complete, or reported before a pause
cut Codex's exit short) rewrites the output without a call; a failed one exits 1 again; a
checkpoint of another problem, model or output is refused, and so is an output that is not what
the checkpoint published. Ctrl-C or SIGTERM sends Codex SIGINT (it ends the turn as interrupted and
keeps the session), waits up to 60 seconds, keeps the checkpoint and exits 130.

`MH_TOKEN_LIMIT`, `MH_TIME_LIMIT_SECONDS` and `MH_TOKEN_WEIGHTS`, when set, are recorded in
`state.json`; apart from the time block, the harness does not budget itself.

## request_probe.py

An offline check of what the model receives: it runs this harness against the real Codex and a
local mock Responses server (a dummy key, one canned reply, no network), records the request body
and checks it: the one-line instructions, exactly one user message equal to the message, the tools
`exec_command` and `write_stdin`, reasoning `{effort, summary: auto}`, no `text.verbosity`,
`parallel_tool_calls` true. It makes one attempt: a failure is reported, not retried. Every check
passes with or without the evaluator's settings: this harness's own settings leave out the
permissions text, the environment context and the `request_user_input` tool that Codex would
otherwise send. With `--runner DIR --workflow FILE` it launches Codex as the evaluator builds the
command and also reports whether the evaluator's policy accepts the harness's arguments. See
`python request_probe.py --help`.
