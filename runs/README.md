# Runs: the experiments' records

Each folder here is one run of a workflow file (`runner/run.py`), exactly as the runner wrote it. The records are
in git so that a pull has the whole history of the experiments. The figures below were written when the records
were committed. Each run's `rounds/index.md` is the authoritative summary, and for a run still in progress it
grows with every round.

| Run | Workflow file | Started | What it is | Result |
|---|---|---|---|---|
| `search-negsssp` | `workflows/workflow.yaml` (as of 2026-10-31) | 2026-10-31 | Code search for single-source shortest paths with negative arc lengths. GPT-6.1 Sol at effort max is both the proposer and the guarantee checker. There is no seed program. It is scored on the 20 graphs of about 10^6 arcs of `data/`. | 12 rounds evaluated, stopped in round 13. The geometric-mean time fell from 0.631 s (round 1) to 0.160 s (round 9), a 3.94× speedup. |
| `matching-search` | `workflows/matching-search.yaml` | 2026-11-25 (in round 8 when committed) | Code search for maximum cardinality matching: Claude Fable 5.2 at effort max proposes a program each round, starting from the pool. 10 rounds, 58 graphs, no guarantee check. Its pool's runs are inside its folder, in `pool/` (below). | Every round 174/174 runs correct. Round 1: 0.0153 s (6.01× the pool's best); round 4: 0.0131 s (7.01×); round 7: 0.0124 s (7.40×), the best so far. |
| `matching-search/pool/matching-pool-fable`, `-revised`, `-gabow`, `-fable-heur` | `workflows/matching-pool-<name>.yaml` | 2026-11-25 | The four base programs on the search's 58 graphs (`train-matching-58/`, 10^4 to 10^6 edges). They are the matching search's pool, which its proposer reads, and the base of its speedups. They lie inside the search's folder since 2026-11-26 (until then `runs/matching-pool-<name>`). | Geometric means: fable 0.121 s, revised 0.261 s, gabow 0.332 s, fable-heur 0.116 s. The best of the four on each graph gives 0.0917 s. |
| `matching-search/pool/matching-pool-leda` | `workflows/matching-pool-leda.yaml` | 2026-11-26 | The LEDA library's own `MAX_CARD_MATCHING` (`seeds/matching-leda`) on the same 58 graphs, for the comparisons. The search's proposer does not read it, and it is not part of the speedups' base. | Geometric mean 0.115 s, all 174 runs correct. It is the fastest of the five base programs on 31 graphs (roadNet-PA 0.69 s, grid-d3-1e6 0.37 s), but slow on the chain graphs (chains-short-1e6-1: 149 s). The best of all five on each graph gives 0.0576 s. |

The `*.console.log` files beside the folders (and in `matching-search/pool/`) are what each run printed on its console.

Removed on 2026-11-26 at the user's request: `matching-fable`, `matching-revised`, `matching-gabow` and
`matching-fable-heur`, the base programs' round 1 on `train-matching/` (22 graphs of about 10^6 edges), behind the
report to Kurt Mehlhorn. That report is self-contained (`reports/2026-11-25-matching-llm-experiment/`), and the
records are in git history at commit 3aed64a4: `git show 3aed64a4:runs/matching-fable/rounds/index.md`.

## What a run folder holds

- `run.json`: the workflow file and the start time. `now.json`: where the run stands (state, node, step, round,
  variables).
- `rounds/index.md` and `rounds/index.json`: every round's figures (`geomean_seconds`, `speedup`, `correct_rate`, the
  runs by category) and every run's result. This is the place to start.
- `rounds/NN/`: one round.
  - `harness/` is the program that was evaluated (its source and `build.sh`).
  - `proposal/` holds `rationale.md`, the `src/` the proposer wrote, and `call-NNN/`: the exact prompt and request, and
    the CLI's whole event stream (`stdout.jsonl`).
  - `build/` has the build log.
  - `evaluation/problem_<instance>-cN/` holds one run: `result.json`, the checker's verdict, and the start of the output.
    The first run of each instance also has `profile-NNN/`, which says where the CPU time went.
- `private/`: the records the runner kept from the proposer, such as the full requests.
- `monitor.jsonl` and `warnings.jsonl`: the runner's own logs.

Paths inside the records are absolute: they name the machine and folder the run was made in (stiefel,
`/home/jyonggang/meta-harness-code`).

## Reading the results

The figures of every round of a run, from a script:

```python
import json
index = json.load(open('runs/matching-search/rounds/index.json'))
for entry in index['rounds']:
    figures = (entry.get('summary') or {}).get('evaluation') or {}
    print(entry['round'], figures.get('geomean_seconds'), figures.get('speedup'), figures.get('correct_rate'))
```

`figures['seconds_by_problem']` gives each instance's mean time in that round.

You can also use the web UI:

```
.venv/bin/python -B ui/web_ui.py --config workflows/matching-search.yaml
```

- History lists every run in this folder.
- Rounds shows the trajectory, the geometric-mean time round by round with the pool programs as references, and
  every run of every round.
- Programs, in its Compare view, puts any chosen programs (pool or rounds) side by side, instance by instance.
- The LLM ledger has every proposer call.

## What is not here

These are left out because they are large or can be rebuilt (`.gitignore`, "runs"):
- **The graphs:** `python3 -I datasets/matching/build.py` builds `data-matching/`, `train-matching/` and
  `train-matching-58/` again, and `datasets/negsssp/build.py` builds `data/` and `train/`. Both are deterministic and
  check each file's SHA-256.
- **The proposers' and checkers' working folders:** these are scratch. What a proposer submitted is in
  `rounds/NN/proposal/` and `rounds/NN/harness/`.
- **The built programs:** each round's `harness/` has the source, and its `build.sh` builds it with the toolchain
  (`toolchain/install.sh`).
