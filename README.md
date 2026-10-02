# TCS meta-harness baseline

A minimal system that uses a stronger model to design Python harnesses for a
fixed weaker model solving open theoretical computer science problems.
The proof judge is included; no separate repository is required.

## Workflow

Each round:

1. Uniformly sample a fresh batch of benchmark problems.
2. Let the proposer inspect the batch, previous attempts, and optional references,
   then write a challenger harness.
3. Evaluate the challenger and current incumbent on the same batch.
4. Keep the higher mean judge score; ties keep the incumbent.

The first valid evaluated harness becomes the incumbent. Scores are
1 for a direct pass, 0.5 for a pass after minor repair, and 0 for rejection.
Provider/judge infrastructure failures stop the run unscored.

The proposer and judge default to GPT-5.6 Sol through Codex at `xhigh`.
The student defaults to Opus 5.5 through Claude Code at `high`, with file tools
and hosted web search but no shell on native Windows.

## Quick start

Requires Python 3.11+, authenticated Codex and Claude Code CLIs, and your own
benchmark CSV or JSONL (default fields: `id`, `problem_statement`).

From the repository root, using your chosen Python environment:

```powershell
python -m pip install -r requirements.txt
Copy-Item workflows/workflow.smoke.yaml workflows/workflow.local.yaml
```

Set `benchmark.path` in the copied file. Paths are relative to the YAML file;
the bundled judge needs no path changes.

```powershell
python run.py check --config workflows/workflow.local.yaml
python run.py search --config workflows/workflow.local.yaml
```

`check` makes no model calls; it does not verify authentication or model access.
`search` starts the paid experiment. The smoke run exports its selected harness
to `runs/tcs-memory-smoke/best/`. Copy the whole directory, including prompt files.

For normal runs, start from `workflows/workflow.yaml`. Set batch size, rounds,
and an unused run directory. `search.evaluation_workers` controls parallel
evaluations across both harnesses. Normal timeouts and target-call caps default
to unlimited; smoke settings retain proposer and judge deadlines.

Resume an interrupted run by adding `--resume` to the search command.
Configuration, inputs, and relevant source/prompts must remain unchanged.
Use a new run directory after changing them.

## Where things live

| Path | Purpose |
| --- | --- |
| `run.py` | CLI and sample → propose → evaluate → select loop |
| `runtime.py` | Model calls, harness execution, and trajectory capture |
| `storage.py` | Persistent memory, problem paths, and source integrity |
| `research.py` | Optional papers and research-source bookkeeping |
| `workflows/` | Normal, smoke, and local YAML settings |
| `prompts/` | Proposer and optional research instructions |
| `judge/` | Standalone proof judge, prompts, configuration, and tests |
| `memory/harnessN/` | Harness `src/`, proposals, and per-problem evaluations |
| `answers/problem_<ID>/` | Optional stronger-model outputs supplied by you |
| `papers/` | Optional research papers |
| `runs/<name>/` | Run checkpoints, research reports, and exported `best/` |

Memory retains code, statements, proofs, judge results, tool events, and exposed
reasoning summaries when available. Reuse it across runs for proposer context;
old scores do not automatically establish a new run's incumbent. Only one
controller should write to a memory directory at a time.

Answers may be absent or incomplete. For proposer research, set
`proposer.papers_dir: ../papers` and/or `proposer.web_search: live`.
PDF extraction requires `pdftotext`. Memory, answers, papers, runs, and
`workflow.local.yaml` are git-ignored.

## Harness interface

Each harness has one Python file defining `solve(problem: str, llm) -> str`,
plus optional `.md`/`.txt` prompt files. Read prompts relative to `__file__`.
Each `llm(prompt)` call passes the harness's text unchanged to the student CLI
and returns final text. No fixed student prompt is prepended. The proposer
controls the student's instructions, use of available web search, and stopping rule.

Each evaluation runs the harness and student in its own
`memory/harnessN/src/.work/episode-.../` directory. The proposer is instructed
to confine runtime writes there; frozen code and prompts remain unchanged.
Scratch files persist across calls within that evaluation and are retained in
memory, but excluded from source hashes and exports. Each solver attempt's
`workspace.json` records the path. These are instructions, not OS-level confinement.

Generated Python runs as your user, not in a hardened sandbox. The proposer sees
evaluation problems, so scores are development results, not held-out results.
A judge pass is not a formal proof certificate.
See [judge documentation](judge/README.md) for the evaluation protocol and CLI.

## Offline tests

```powershell
python -m unittest discover -s tests -v
python -m pip install pytest
Push-Location judge
python -m pytest -q --ignore=tests/test_live_smoke.py
Pop-Location
```

These checks use fake model responses; live judge tests are explicitly excluded.
