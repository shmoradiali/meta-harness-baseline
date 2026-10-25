# Standalone goal seed

Copy `harness.py` anywhere. It needs Python 3.9+ and an installed, authenticated Codex CLI
(implemented against 0.160.0); it imports only the Python standard library.

```sh
python harness.py --problem /absolute/problem.md --output /absolute/ANSWER.md \
  --model YOUR_FIXED_MODEL --reasoning-effort YOUR_FIXED_EFFORT
```

The evaluator starts it with exactly these four arguments. The optional `--sub-agents true` and
`--agent-threads N` (defaults `false` and 1) turn on Codex sub-agents; `--agent-threads` counts
the root plus all concurrent subagents, and with `--sub-agents false` it must be 1.
`--codex /path/to/codex` selects the executable. Model, effort, delegation and thread limit are
pinned in both process flags and thread configuration, and are not choices offered to the
model; subagents run with the same model and effort. The caller may enforce additional
permissions and budgets through its CLI transport; this seed has no hidden model callback.

The code visibly owns the complete loop: `subprocess.Popen([codex, "app-server", "--stdio", ...])`,
JSON-RPC initialization, persistent thread start/resume, `thread/goal/set`, `turn/start`, and the
event loop. It normally lets Codex continue its goal automatically; after 30 idle seconds it sends
an explicit continuation. Only a complete root goal, a successfully completed root turn, and a
nonempty final agent message publish `ANSWER.md`. Commentary, asynchronous questions,
subagent answers, failed turns, provider errors, and partial progress are not accepted as answers.

Beside the output it keeps `ANSWER.md.state.json` (thread checkpoint and fixed configuration),
`ANSWER.md.events.jsonl` (raw bidirectional protocol) and `ANSWER.md.stderr.log`; in its own working
directory, `ANSWER.md.work/` (the model's working directory). Restart the same command to resume the saved thread. A different
problem/configuration cannot reuse that checkpoint. The answer and checkpoint use atomic writes.
The output is published by the client, outside the model's working directory. The calling
transport or local Codex configuration controls filesystem/network permissions.

Connection/provider failures, RPC timeouts, and process crashes retry every **600 seconds**,
indefinitely, reusing the same thread. A missing saved thread is never replaced silently. Permanent
protocol/configuration errors and a goal at its token budget (`budgetLimited`) stop with a nonzero
exit and no incomplete answer. The account's usage limit is a retry: Codex saves the goal as
`usageLimited`, and the next start resets it with a new turn (`paused`, `turn/start`, `active`).
Ctrl-C or SIGTERM retains the checkpoint and closes the app-server. Normal shutdown
closes stdin and waits up to 60 seconds for a clean exit (a killed app-server leaves its usage
uncertain), using termination only as a bounded fallback.
Requests for approvals or user input receive an explicit
unsupported-request response; this unattended client does not fabricate approval or user input.
There is no runtime token estimate: the raw CLI stream remains available to the caller for actual
usage accounting, including retries and subagents. Mathematical correctness still needs judging.

Protocol reference: [Codex App Server](https://learn.chatgpt.com/docs/app-server).
Goal methods are experimental in CLI 0.160.0, so initialization enables `experimentalApi`, and
the goals feature is on (`features.goals = true`) in both the process flags and the thread
configuration. Initialization also opts out of the streaming delta notifications
(`optOutNotificationMethods`); the completed items carry the same text.
This loop is an editable starting point; a proposer can replace it without importing this repository.
