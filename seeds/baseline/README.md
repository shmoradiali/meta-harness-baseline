# The baseline seed

`harness.py` gives the model the problem as it is, in one `codex exec` session, with Codex's shell
as its only tool and nothing else in its context. It is a standalone `codex-cli-v1` harness (Python
standard library only) for Codex CLI 0.160.0; `catalog.json` beside it is part of it.

```sh
cd /absolute/work   # the model's working folder
python harness.py --problem /absolute/io/problem.md --output /absolute/io/ANSWER.md \
  --model YOUR_FIXED_MODEL --reasoning-effort YOUR_FIXED_EFFORT [--codex /path/to/codex]
```

The evaluator starts it with exactly these four arguments, in the model's working folder (which
the model's commands see as `/work`, empty at the start); the problem and the output are in a folder
of the harness's own, which the model's commands cannot reach. `--codex` (default: `codex` on PATH)
selects the executable. It exits 0 once the output holds its answer, 130 when it is stopped
(below), and 1 when the run ends without an answer: no Codex, an empty problem, a checkpoint it
refuses, a turn that completed without a final message, or no failed attempt left (below).

## One run

1. The message is problem.md byte for byte (never stripped), then `"\n\n"` and a time-limit block:
   the time limit in hours, the start (now, UTC, to the second) and the deadline. The limit is
   `MH_TIME_LIMIT_SECONDS` (default 43200 s, 12 hours).
2. One process: `codex exec --json ... --cd . -- -`, the message on stdin, in the working folder,
   with the given model and effort and the flags of a benchmark's minimal-context Codex command:
   - `--ignore-user-config --ignore-rules --strict-config`: no config.toml of Codex's home and no
     rules files are read, and an unknown setting is an error;
   - base instructions: one line, `Use the available shell tools to solve the user's task.`
     (`model_instructions_file`), instead of Codex's coding-agent prompt;
   - `model_catalog_json`: a catalog built from the model-neutral `catalog.json` template, with
     its identity taken from `--model`. The evaluator supplies selected public account metadata
     in the harness-only file `MH_MODEL_CATALOG`: context and maximum context windows, effective
     context percentage, supported reasoning levels and reasoning-summary support. Provider
     credentials and account prompt instructions are excluded. The model gets exactly two tools,
     `exec_command` and `write_stdin` (a shell; no
     patch, plan, image, web or agent tools), reasoning summaries `auto`, no verbosity parameter
     and tool outputs truncated to 10,000 bytes. `model_context_window` uses the selected model's
     positive `max_context_window`, or its `context_window` if no maximum is supplied; Codex
     applies the metadata's effective percentage. Without matching metadata, the generic
     template's default context is used. Switching the workflow's base-model name therefore
     needs no seed edits. Codex sends the supplied effort; each other field is as Codex gives
     an unknown model;
   - no other context: no AGENTS.md (`project_doc_max_bytes=0`,
     `project_doc_fallback_filenames=[]`), `personality="none"`, no MCP servers, no skills
     instructions or bundled skills (`skills.include_instructions=false`,
     `skills.bundled.enabled=false`), no sub-agents (`agents.enabled=false`), no plan tool, no
     memories (`memories.use_memories=false`, `memories.generate_memories=false`) and no
     orchestrator skills or MCP (`orchestrator.skills.enabled=false`,
     `orchestrator.mcp.enabled=false`);
   - none of Codex's own texts: no permissions text (`include_permissions_instructions=false`), no
     apps text (`include_apps_instructions=false`), no collaboration-mode text
     (`include_collaboration_mode_instructions=false`) and no environment context
     (`include_environment_context=false`; it would tell the model the working folder, the shell,
     the date and the time zone);
   - no `request_user_input` tool (`tools.experimental_request_user_input.enabled=false`); the
     catalog already leaves out the sleep tool;
   - `allow_login_shell=false` (commands run in a non-login shell; the tool has no `login`
     parameter); `--enable code_mode_host shell_tool unified_exec` (code mode itself stays off:
     code_mode_host adds no tool); `--disable` for every other feature that could add a tool, a
     text or a shell snapshot (`DISABLE`), the goal feature among them;
   - `web_search="disabled"`, `--skip-git-repo-check`.

   These are the harness's own choices; of them the evaluator fixes only web search (off, whatever
   a harness asks). It adds its sandbox (the model's commands get a shell and the toolchain, no
   network) and the model provider with its login (with `--ignore-user-config` it gives what its
   private Codex home's config.toml holds as `-c` flags). No `model_auto_compact_token_limit` is
   set: Codex compacts where it would by itself.
3. The answer is the turn's last completed agent message that no tool call follows (at
   `turn.completed`), with any `<think>`/`<thought>` block removed and stripped. It is written to
   the output, atomically, as soon as the turn completes with it, before Codex exits. The output
   never holds a partial answer, nor one the checkpoint does not record (below). A turn that
   completes, with no error after it, without such a message has an empty answer: the run ends
   without one (exit 1, `outcome` `empty`).

## The token cap's grace

The evaluator stops a Codex call at the run's token cap and, if it grants a grace, writes the limit
file whose path is `MH_LIMIT_FILE` (JSON: its `message` for the model and its `deadline`, UTC). When
a call ends and that file is there (the call stopped at the cap, or one that just completed), the
harness resumes the session at once with the file's message, as a benchmark's harness does with
its grace prompt, and that turn's answer is the run's: it is published, and the harness exits 0. A
failed grace turn is resumed as any other (below), until the evaluator's deadline stops the run; a
grace turn without a final message ends the run without an answer, and so does a cap reached
before Codex opened a session (there is none to resume). A start that finds the file (a restart in
the grace) resumes the session with its message again, whose deadline the evaluator has renewed.
The checkpoint records when the grace began (`grace`).

## Failures

An attempt fails when Codex exits nonzero, or when it reports an error that no answer comes after
(`outcome` `failed`; its words in `error`). The next attempt starts 60 seconds later and resumes the
session: `codex exec resume --json ... <session> -- -` with the message
`Continue the interrupted task from where it stopped.` (exactly). An attempt that failed before
Codex opened a session (or whose session Codex never saved) sends the first message again instead.

Failed attempts are counted in a row, whatever their cause (the provider's too), as a benchmark's
Codex harness counts them. The count starts afresh after any attempt in which the model made
progress (`progress` in the attempt's record): its turn completed, or the model gave at least one
item (a reasoning summary, a message or a command), so the provider answered the model at least
once. A problem that asks for its final answer in `\boxed{}` gets 3 in a row; any other problem (a
proof, say) gets 10 in a row (`recovery_limit` in `state.json`). When a failure finds none left,
the harness gives up: the run ends without an answer (exit 1, `status` `failed`), where a
benchmark's harness leaves the run to be done again from scratch. It starts no fresh session.

With the evaluator's `runner.restart_on_model_failure` (on by default), a model request that fails
for the provider's or the network's sake stops the whole run at once and the evaluator starts it
again from scratch, so this harness never sees such a failure: its own recovery is what is left
when that setting is off, and for failures the evaluator does not restart (a context window that
is exceeded, say).

The harness does not stop at its own reading of the time limit: the evaluator stops the run at its
time limit (`MH_TIME_LIMIT_SECONDS`, of the run's active time). The active time (`active_seconds`
in `state.json`, recorded only) is the time the harness has run, over all its starts, as the
evaluator's time limit counts: not the time between a stop and the next start (a pause, however
long), and not the time block's deadline, which is wall-clock time.

The output holds the last answer a turn completed with (`published` in `state.json`) from the
moment it is written. A failure after it (Codex exits nonzero, or reports an error after it) fails
the attempt all the same: the attempts go on as above, the answer stays in the output and a later
turn's answer replaces it; a restart writes it again if the output was deleted. Except when it is
stopped (below), the harness never kills Codex or interrupts a turn: each process ends by itself.

## Checkpoint and restart

Beside the output, in the hidden folder `.ANSWER.md.harness/` (in the harness's own folder, which
the model's commands cannot reach), it keeps `state.json` (the problem's hash, model, effort and
the hash of the output's path, and no path of the machine, as the records copy it where others
read it; the first message, its start and its deadline; the active time, saved with every change
and, while Codex runs, on its events at most once a minute (a pause that kills the harness loses
the time since the last save); the current session, and every session the run opened (`sessions`);
the failed attempts in a row and the problem's `recovery_limit`; when the token cap's grace began;
each attempt: its kind (`start`, `restart`, `recovery`, or `grace` for the first attempt of the
grace), times, exit code, outcome, Codex's words for a failure (an absolute path in them as
`<path>`), how many items the model gave and whether it made progress; the answer, and what the
output holds; the status), `events.jsonl` (Codex's JSON events, all attempts), `stderr.log`, and
the two files Codex reads (`instructions.md`, `catalog.json`). The same command after a pause
resumes the session with the same sentence, without counting a failed attempt (with no session, it
sends the first message again, with its original times). A checkpoint with an answer (complete,
or reported before a pause cut Codex's exit short) rewrites the output without a call; a failed one
exits 1 again; a checkpoint of another problem, model or output is refused, and so is an output
that is not what the checkpoint published. Ctrl-C or SIGTERM sends Codex SIGINT (it ends the turn
as interrupted and keeps the session), waits up to 60 seconds, keeps the checkpoint and exits 130.

`MH_TOKEN_LIMIT`, `MH_TIME_LIMIT_SECONDS` and `MH_TOKEN_WEIGHTS`, when set, are recorded in
`state.json`; apart from the time block and the limit file, the harness does not budget itself.

## request_probe.py

An offline check of what the model receives: it runs this harness against the real Codex and a
local mock Responses server (a dummy key, one canned reply, no network), with the harness's folder
and the working folder laid out as the evaluator lays them out, records the request body and checks
it: the one-line instructions, exactly one user message equal to the message, the tools
`exec_command` and `write_stdin`, reasoning `{effort, summary: auto}`, no `text.verbosity`,
`parallel_tool_calls` true; and the context window Codex counts in its session, as derived from
the selected account metadata. With `--runner DIR --workflow FILE`, model and effort default to
the workflow's base model and its public metadata is supplied automatically. Without a workflow,
give `--model` and `--reasoning-effort`; `--model-catalog FILE` optionally supplies metadata.
It makes one attempt: a failure is reported, not retried. Every check
passes with or without the evaluator's settings: this harness's own settings leave out the
permissions text, the environment context and the `request_user_input` tool that Codex would
otherwise send. With `--runner DIR --workflow FILE` it launches Codex as the evaluator builds the
command and also reports whether the evaluator's policy accepts the harness's arguments. See
`python request_probe.py --help`.
