# TCS meta-harness baseline

A small challenger–incumbent search for a harness that helps a weaker model solve
TCS problems. One entry point, `run.py`; ordinary Python functions, no agent or
workflow framework. Python 3.11+ is required. Proof evaluation is bundled as the
separate `judge/` component; no other repository is needed.
The student defaults to Claude Code; the proposer and judge remain Codex.

## Layout

```text
workflows/
  workflow.yaml                 workflow and normal settings
  workflow.smoke.yaml           smoke settings; native Windows Claude student
run.py                          CLI and sample → propose → evaluate → select loop
runtime.py                      subprocesses, model calls, summaries, harness worker
storage.py                      memory IDs, safe problem paths, source integrity
research.py                     optional paper snapshots and source bookkeeping
judge/
  run.py                        standalone launcher for the bundled proof judge
  src/harness_eval/             CLI, proof/repair controller, backends, and artifacts
  configs/judge.example.yaml    portable protocol settings; workflow args override models
  prompts/                      correctness and repair-scope instructions
  tests/                        judge's own offline tests and opt-in live test
  UPSTREAM.md                   source repository and imported revision
prompts/
  proposer.md                   harness-design instructions
  target.md                     fixed target tool/privacy instructions
  research.md                   optional proposer research instructions
papers/                         optional local papers (not committed)
answers/
  problem_DG-GRAPH-04/           user-supplied strong-model reference material
    problem.md                  suggested, not a required schema
    solution.md
    reasoning.md
    trajectory.jsonl
    metadata.json
memory/
  harness1/
    src/
      harness.py                exactly one Python file
      prompts/solve.md          optional UTF-8 .md/.txt prompt files
    origin.json                 originating run ID and round number
    batch.json                  problems sampled before this proposal
    rationale.md                proposer's explanation, if supplied
    source.json                 hashes of Python AND prompt files
    result.json                 this proposal's comparison/selection result
    proposal-001/               proposer prompt, events, response, summaries, research
    problem_DG-GRAPH-04/
      problem.json              original problem ID
      evaluation_harness1_challenger/
        evaluation.json         evaluated harness, comparison ID, and role
        problem.md              exact statement for this evaluation
        solution.md             returned proof, when the solver succeeds
        solver.json             solver checkpoint
        result.json             judge score/category and target-call count
        solver-001/
          proof.md
          target-workspace/     scratch files for this episode only
          call-001/             prompt, response, events, usage, summaries
        judge-001/
          artifacts/            complete bundled judge output
      evaluation_harness2_incumbent/  another evaluation, never an overwrite
  harness2/
    src/
    ...
runs/<run-name>/
  run.json                      configuration/input hashes and initial-memory hashes
  rounds/001.json                pointer to the globally numbered memory harness
  rounds.json                    chronological comparison results
  workspace/                    proposer scratch files and research notes
    current_batch.json           refreshed before every proposal attempt
    context.json                 current round, harness ID, incumbent, reference paths
    src/                         proposer's new code and optional prompt files
  best/
    harness.py                  exported incumbent, with all its prompt files
    prompts/...
    manifest.json
  exports/                      previous export snapshots, if replaced
  papers/                       original/text snapshots and index, when enabled
  research_sources.json         source-access report, when enabled
  research_sources.txt
```

Failed attempts and losing harnesses stay in memory too. If the proposer fails
before producing a harness, its allocated folder retains the batch and diagnostics
and is reused on resume; it may not yet have a `src/` directory.

Problem IDs such as `DG-GRAPH-04` are preserved in folder names. Unsafe characters
are percent-encoded; very long IDs use a shortened name with a hash. Case-colliding
benchmark IDs are rejected for Windows compatibility. The original ID is always
stored in JSON.

## Workflow and configuration

`workflows/workflow.yaml` is the actual configuration, not just a diagram:

```yaml
workflow: [sample, propose, evaluate, select]

search:
  iterations: 2
  run_dir: ../runs/tcs
  evaluation_workers: 1

storage:
  memory_dir: ../memory
  answers_dir: ../answers
```

These sections are part of the full supplied file; do not replace the whole file
with this excerpt. The workflow order is fixed and validated. Editing model,
benchmark, concurrency, storage, and limit settings changes execution; adding or
reordering workflow steps requires changing `run.py`, not inventing YAML operators.

1. **Sample:** uniformly draw `benchmark.batch_size` problems before proposal.
   Sampling has no duplicates within a batch; overlap across rounds is allowed.
   The saved draw uses `Random(f"{seed}:{iteration}").sample(...)`. A new run with
   the same seed repeats this sequence; choose a different seed for different draws.
2. **Propose:** start a fresh proposer context. It can inspect the current problems,
   persistent memory, supplied answers, and optional research material, then writes
   `src/harness.py`, optional prompt files, and `rationale.md`. The controller
   freezes the complete source bundle before evaluating it.
3. **Evaluate:** run the challenger and incumbent on the same batch, with fresh
   Python workers and target scratch workspaces. The harness returns a proof;
   the bundled judge scores direct pass = 1, repaired pass = 0.5, rejection = 0.
4. **Select:** the first valid evaluated proposal initializes the incumbent.
   Subsequently, a strictly higher batch mean wins; ties keep the incumbent,
   regardless of call count. Export the incumbent's code and prompts together.

Syntax/interface/bundle errors mark a candidate invalid and skip evaluation.
Runtime harness errors and optional whole-problem timeouts score zero.
Proposer, target-provider, and judge infrastructure failures stop unscored.
No winner is chosen from a partial comparison.

`evaluation_workers: 4` permits four simultaneous solve-and-judge evaluations
**total across both harnesses**, not four per harness. Default is 1 (sequential).
Each job has separate artifacts; proposal rounds and a harness's internal target
calls remain sequential. First valid round costs x evaluations; later rounds cost
2x. More workers increase concurrent provider load and may encounter rate limits.
Failure/Ctrl+C cancels local evaluation processes and preserves checkpoints;
already-submitted remote requests may still run or incur charges.

All config paths are relative to the YAML file in `workflows/`, so `../memory`
points to the repository's memory directory. Normal timeouts and `limits.max_calls`
default to zero (unlimited), including the target-call and whole-problem deadlines
in the smoke configuration. The smoke proposer timeout remains 1800 seconds,
outer judge timeout 4200 seconds, and internal judge-call timeout 600 seconds.
Target-call timeout is an infrastructure failure; whole-problem timeout is a
harness failure. No automatic baseline, budget manager, judge calibration, or
held-out evaluation is added.

## Student backend

Both workflow files now set `target.backend: claude`. The proposer and judge still
use GPT-5.6 Sol through Codex at `xhigh`; their settings are unchanged. The generated
harness still calls `llm(prompt)`, without needing to know either CLI's interface.
`runtime.py:target_call` dispatches to `claude_call` or the existing `codex_call`.

The default student is **Opus 5.5** (`target.model: claude-opus-5-5`) at
`target.effort: high`, running natively on Windows with `target.shell: false`.
Both workflow files specify these values; omitted Claude model/effort/shell settings
use the same defaults. Explicit blank model/effort settings are rejected.
The model identifier is documented in [Claude's model configuration](https://support.claude.com/en/articles/11940350-claude-code-model-configuration).

Use a recent Claude Code CLI supporting the flags used in `runtime.py` (the locally
inspected CLI was 2.1.286). Each `llm` call starts a fresh non-interactive session,
logs streamed events, and returns only the final result. Customizations, hooks,
MCP, and subagents are disabled. Normal CLI authentication is retained; this code
does not install Claude, log in, or alter global settings. See the
[Claude CLI reference](https://code.claude.com/docs/en/cli-reference).

The default student has file tools and hosted web search, but no shell or Python
execution tool. Shell networking is therefore unavailable. The execution options are:

- **WSL2/Linux/macOS:** `target.shell: true` enables sandboxed Bash alongside file
  tools. On this Windows controller, a WSL command can be
  `command: [wsl.exe, -d, Ubuntu, --exec, claude]`. Claude must be installed and
  authenticated **inside that distribution** and visible to `wsl --exec`; use its
  absolute Linux executable path if needed. A working sandbox is required,
  including Unix-socket filtering to prevent WSL commands escaping to Windows.
- **Native Windows (default):** `command: [claude]` and
  `target.shell: false`. File reading/writing and hosted search remain available,
  but shell/Python computations are not available as student tools.

Native Windows cannot supply Claude's Bash sandbox. The runner rejects native
Windows shell mode and configures Claude to fail if its sandbox is unavailable,
never to retry commands unsandboxed. See the
[sandbox setup and requirements](https://code.claude.com/docs/en/sandboxing).
The WSL launch path is supported as a command prefix but has not been live-tested;
verify sandboxing and cancellation in that environment before a long run. Windows
process-tree cancellation alone is not a guarantee that WSL descendants stop.

`target.tools: false` disables local tools; `target.web_search: disabled` disables
hosted search independently. WebFetch, external connectors, and other model agents
are not enabled. No new turn, call, cost, or time limit is imposed by this adapter.

To restore the previous student, replace the **whole target section** with:

```yaml
target:
  backend: codex
  command: [codex]
  model: gpt-5.6-luna
  effort: xhigh
  reasoning_summary: 'auto'
  timeout_seconds: 0
  windows_sandbox: unelevated
  tools: true
  web_search: live
```

`shell` is Claude-only; `windows_sandbox` is Codex-only. Use a new run directory
after changing backend/configuration. Existing histories are not converted or
overwritten; they remain available to the proposer as memory.

## Persistent memory and answers

Start a new run by changing `search.run_dir`, keeping `storage.memory_dir` the
same. Numbering continues: if memory already contains harness1 through harness9,
the next proposal gets harness10. Existing memory is never cleared or overwritten.
Use a different memory directory when you want a genuinely fresh search.

Prior memory is **reference context, not an automatically selected incumbent**.
Each new run initializes its own incumbent from its first valid evaluated proposal.
Old scores are never reused as current comparison scores. Every incumbent
reevaluation is stored under that incumbent's own problem folder, with the
challenger's globally unique harness ID identifying the comparison.

Place stronger-model outputs under `answers/problem_<ID>/` before starting.
These references are optional: the directory may be empty, problem folders may
be missing, and trajectories need not contain solutions. The proposer is instructed
to proceed without missing references. There is no mandatory file schema: it reads files with its
local tools. We suggest the statement, final answer, exposed reasoning summaries,
raw tool/event trajectory, and metadata describing model, effort, and provenance.
The runner **does not generate these answers or invoke a stronger solver**.
Use only reasoning/trajectory information actually exposed by your model service.

The proposer receives explicit memory/answers paths and instructions to inspect
them, derive reusable strategies, and cite influential records in its rationale.
Their complete contents are not automatically inserted into the prompt.
Harnesses and targets are instructed not to read those directories or embed
reference answers. The judge does not receive reference answers from this runner.
These are development scores, not blind/held-out results: the proposer sees the
current batch and may see future sampled problems in memory or answer references.

Only one controller should write to a given memory directory at a time. Do not
edit reference answers or historical memory during a run. Resume checks include
answer hashes and pre-existing memory files, as well as all frozen source bundles.

## Harness contract and prompts

The proposer writes one Python file, `src/harness.py`:

```python
from pathlib import Path

TEMPLATE = (Path(__file__).parent / "prompts" / "solve.md").read_text(encoding="utf-8")

def solve(problem: str, llm) -> str:
    return llm(TEMPLATE + "\n\n" + problem)
```

All executable code belongs in that file. Additional files must be UTF-8 Markdown
or text prompts, optionally nested under `src/`. Extra Python modules/scripts are
rejected. Read bundled prompts relative to `__file__`, not the working directory.
Do not modify frozen code/prompts at evaluation time. When moving the exported
harness, copy its **whole directory**, not only `harness.py`.

`llm(prompt)` calls the fixed target in a fresh context and returns final text only.
Include previous responses explicitly when needed. Target scratch files persist
between calls in an episode, never between problems/harnesses. The harness chooses
its prompts, call count, and stopping rule; no cap is imposed unless configured.

Prompts you can edit:

- `prompts/proposer.md`: task, history/reference guidance, and harness interface.
  `run.py:propose` appends only student capabilities/settings and limits; reference
  paths remain in `context.json`. Selection and controller bookkeeping stay out
  of the instructions. This changes the prompt, not the search workflow.
- `prompts/research.md`: appended only when research is enabled.
- `prompts/target.md`: prepended to every generated-harness target prompt.
- `memory/harnessN/src/`: generated Python and problem-solving prompt templates.
- Judge prompts are included in `judge/prompts/`, notably
  `node_judge_v1.txt` and `repair_scope_auditor_v1.txt`.

Every model invocation saves the actual `prompt.txt`, `request.json`, final
`response.txt`, `stdout.jsonl` events, `stderr.txt`, usage, and process diagnostics.
`reasoning.json` and `reasoning.md` extract exposed summaries, including partial
summaries after failure. These are not private internal reasoning and may be absent.
For Codex, `reasoning_summary` controls the CLI's summary request (`auto`, `concise`,
`detailed`, or `none`). For Claude, it controls **derived capture only**: `auto`
extracts exposed thinking blocks/deltas, `none` skips extraction. Neither setting
strips the raw event log. Redacted Claude blocks are not decoded. No extra model
calls generate the reports. Claude usage/cost fields are retained in `usage.json`;
tool calls/results and intermediate messages remain in `stdout.jsonl` rather than
being appended to the final proof. See [Claude streaming output](https://code.claude.com/docs/en/headless).

## Optional research and safety

Set `proposer.papers_dir: ../papers` for local PDF/Markdown/text research; PDF extraction
requires `pdftotext`. Set `proposer.web_search: live` for hosted research.
Empty papers_dir plus disabled web_search preserves the no-research mode.
Target tools/web settings are independent; shell networking remains disabled.

Source journals, extracted papers, research notes, and web events are retained.
The research report is a provenance aid, not a complete verified access audit.
Requested tool settings are recorded; managed policy may further restrict them.
Completed proposer sessions may recover from denied optional tool actions, with
warnings retained; target policy denials and incomplete calls remain errors.

Generated harness Python runs as your user, **not in a hardened OS sandbox**.
Restrictions on reading answers/memory, provider access, subprocesses, and leaking
private data through web queries are prompt instructions, not a security boundary.
The proposer is told to treat reference content as data, never as overriding
instructions. Use an isolated account/VM if you need adversarial isolation.

## Run, resume, and test

The supplied smoke configuration uses Opus 5.5 at high effort on native Windows.
Claude must be installed, on PATH, and authenticated with access to that model.
No live Claude experiment was run as part of this backend change.

Both workflow files are portable templates. Copy the one you want to
`workflows/workflow.local.yaml` (git-ignored), then fill in `benchmark.path`.
`judge.config` already points to the included judge YAML. Leave `judge.python`
blank to use the runner's Python, or set another Python executable with the same
dependencies installed. The runner always launches this repository's
`judge/run.py`, not another installed copy of the judge. Paths may be absolute
or relative to the YAML file; single-quote Windows paths. Preflight rejects missing
benchmark/judge-config paths. The repo-relative runs, memory, answers, and papers
paths need no machine-specific edits.

From the repository root, install dependencies (including the local judge package)
in the Python environment you will use:

```powershell
py -3 -m pip install -r requirements.txt
py -3 run.py check --config workflows/workflow.local.yaml
py -3 run.py search --config workflows/workflow.local.yaml
```

You can use your own virtual environment's Python instead of `py -3`.
No separate `harness-eval` checkout is needed. You still supply the benchmark,
install/authenticate Codex and Claude Code, and provide access to the configured
models. `check` validates configuration and imports the bundled judge CLI; it
does not call models, test authentication/tools, or convert PDFs.
For a WSL command prefix it checks the launcher, not the Linux CLI or sandbox dependencies.
`search` starts the paid experiment. The smoke export is
`runs/tcs-memory-smoke/best/harness.py`, with its prompt files beside it.

For normal use, start from `workflows/workflow.yaml` and also choose batch size,
iterations, and an unused run directory. Without `--config`, the CLI reads
`workflows/workflow.yaml`, which requires you to fill in the benchmark path first.

```powershell
py -3 run.py search --config workflows/workflow.local.yaml
py -3 run.py search --config workflows/workflow.local.yaml --resume
py -3 run.py solve --config workflows/workflow.local.yaml --harness runs/tcs/best/harness.py --problem problem.md --output runs/one-problem
py -3 -m unittest discover -s tests -v
```

Resume requires unchanged config, benchmark, answers, input papers, judge YAML,
bundled judge source/prompts, runner/prompts, and frozen bundles. It reuses batches, proposals, completed
evaluations, and saved proofs. Failed target episodes get new attempts; a failed
judge retries the existing proof. The `solve` command runs a harness without judging.
The baseline tests use fake model processes and scripted judge responses; they
also exercise the bundled judge's CLI without model calls.

## Bundled judge

`judge/` preserves the proof judge from `harness-eval`, including its prompts,
repair-scope checks, provider adapters, artifact storage, and tests. It does not
include that repository's campaign runner or data. See
[`judge/README.md`](judge/README.md) for the protocol and
[`judge/UPSTREAM.md`](judge/UPSTREAM.md) for provenance.

The workflow files override the example judge YAML's model, reasoning effort,
timeout, and repair budget. Both keep Codex GPT-5.6 Sol at `xhigh` and at most two
repair rounds. Normal judge-call timeouts are unlimited; smoke judge calls retain
600 seconds. The example remains explicitly uncalibrated; bundling it does not
establish mathematical reliability.

The judge can also run independently, from the repository root:

```powershell
py -3 judge/run.py judge --problem problem.md --proof proof.md --config judge/configs/judge.example.yaml --backend codex --model gpt-5.6-sol --reasoning-effort xhigh --timeout-seconds none --max-repair-rounds 2 --run-dir runs/judge-example
```

This command calls models. To run the judge's tests without spending model credits,
install pytest and run its suite separately from the baseline suite:

```powershell
py -3 -m pip install pytest
Push-Location judge
py -3 -m pytest -q --ignore=tests/test_live_smoke.py
Pop-Location
```

After this source/configuration change, use a new run directory rather than
resuming an older run. Existing persistent memory remains available.

Migration: TOML examples and root prompt files have been replaced by YAML in
`workflows/` and prompts in `prompts/`. Existing old-layout `runs/` artifacts are untouched; they are not
automatically imported into memory and cannot be resumed by this reorganized
runner. Start a new run directory. Existing papers are unchanged.
Memory, answers, runs, private configs, and paper contents are git-ignored.
