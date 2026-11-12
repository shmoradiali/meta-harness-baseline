# MathArena data: September 2026 (35 + 35 active problems)

The active search uses 70 problems from MathArena's September 2026 ArxivMath and BrokenArxiv
sets: 35 answer problems and 35 proof problems in `jobs-0926/`. This is the exact selection from
the earlier 70-problem search, recovered from commit `384b23c` and restored on 2026-10-27.
The workflow's `models` entries select the current base model, proposer and judge; the proposer
and judge use the configured proxy API route. MathArena's reference figures for this edition are
GPT-6.1 Sol (max)'s recorded runs. Compare later rounds with their own fresh seed round to measure
the harness's gains.

## Active September edition

The original sample contains 50 problems from each September set, selected by sorting their ids
by `sha256("mh-sample-v1:" + id)`. The restored selection keeps the same 35 of each kind as the
earlier search: problems whose four runs had finished first, then partly finished problems,
then started problems, then the rest, each group in sample order. `build.py` pins the exact ids
and `0926/MANIFEST.json` records them under `cut.kept`:

- answer-01, -02, -03, -05, -07, -08, -09, -11, -12, -14, -16, -17, -18, -19, -20, -21, -22,
  -23, -24, -25, -27, -28, -29, -30, -31, -33, -34, -35, -37, -38, -39, -42, -43, -46, -47;
- proof-01, -02, -04, -05, -08, -09, -10, -12, -14, -15, -17, -18, -20, -21, -22, -23, -25,
  -28, -29, -31, -32, -33, -34, -35, -36, -37, -39, -40, -41, -43, -45, -47, -50, -51, -52.

The remaining 30 sampled problems stay in `jobs-0926/cut/` and are not run. The 70 active files
are exactly the text MathArena's solver received before its time-limit block. They carry neutral
ids; `answer-NN` means arxivmath-0926-NN and `proof-NN` means brokenarxiv-0926-NN. The same
neutral ids in the August edition refer to different problems.

| Where | Scope |
| --- | --- |
| `jobs-0926/answer-NN.md`, `proof-NN.md` | the 70 active problem files |
| `datasets/matharena/0926/MANIFEST.json` | all 100 sampled problems, pinned sources, hashes, licence, and the exact 70 kept ids |
| `datasets/matharena/0926/reference.json` | MathArena's figures on the 70 active problems: 140 recorded runs of GPT-6.1 Sol (max) |
| `datasets/matharena/0926/references/<id>/` | problem and reference files for all 100 sampled problems; the proposer can read them when `proposer_access.answers` is true |
| `datasets/matharena/0926/calibration/items.json` | the original broader judge calibration: 200 GPT-6.1 Sol runs and 513 runs of four other models across the 100-problem sample |

The broader calibration and judge references are preserved from the original September build.
They do not add problems to the search. The proposer can read references through the workflow's
`proposer_access.answers` switch (currently enabled); dataset metadata and calibration stay hidden.
The harness and solver cannot read any of these folders. `reference.json` is a judge-side UI comparison with MathArena's
GPT-6.1 Sol runs; the current base model is selected independently in the workflow.

| Scope | Expected performance | Expected cost per problem | Runs |
| --- | --- | --- | --- |
| the 70 active problems | **87.86%** ± 5.41 | **$0.8606** (430,306 weighted tokens at Sol's historical prices) | 140 |
| answer problems (35) | 94.29% | | 70 |
| proof problems (35) | 81.43% | | 70 |

These recorded runs used MathArena's GPT-6.1 Sol (max), Codex 0.159.0, a 1,050,000-token context
window, and Gemini 3.8 Flash judging. Historical Sol's input/cached/output prices were $2 / $0.10 /
$10 per million tokens, so its weighted tokens equal cost × 500,000. The active model's configured
prices and cache weight may differ; use the models and units recorded with each run when comparing costs.

Build or check this edition explicitly (the builder's default remains the historical August
edition):

```bash
python3 datasets/matharena/build.py --edition 0926 --pyarrow DIR
```

`--from DIR` reads cached pinned parquet files offline; `--rewrite` regenerates tracked metadata
from those verified files. The build checks all 200 recorded Sol messages against their problem
texts, retains the 100-problem references and calibration, and writes the 70 active problem files
plus the 30 excluded files in `cut/`. Its sources, licence and MathArena protocol are pinned in
`0926/MANIFEST.json`.

## Historical August edition (25 + 25 problems)

The matharena branch used these 50 problems from 2026-10-25 to 2026-10-27: MathArena's sets of August
2026, MathArena/arxivmath-0826 (57 problems; each asks for one final answer) and
MathArena/brokenarxiv-0826 (56 statements to prove; each is a paper's theorem altered so that it no
longer holds, which the solver is not told), 25 of each, with the runs MathArena recorded for
GPT-6 Astra (low) on them (MathArena/arxivmath-0826_outputs and brokenarxiv-0826_outputs). The
August files and metadata remain intact, apart from this documentation: `jobs/` and the files
directly under `datasets/matharena/`. Everything below describes this historical August edition.

Before the August switch, the search used the September 2026 sets with GPT-6.1 Sol (max)'s
recorded runs. That edition's files are in `jobs-0926/` and its metadata in
`datasets/matharena/0926/`; the restored 70-problem September selection is active again, as
described above.

Data: MathArena, SRI Lab, ETH Zurich (https://matharena.ai): Dekoninck et al., Beyond Benchmarks:
MathArena as an Evaluation Platform for Mathematics with LLMs, arXiv:2605.00674. Licence CC BY-SA
4.0 (Hugging Face `cardData.license` of all four sets, checked 2026-10-25); the problems and
references here are redistributed under the same licence. `MANIFEST.json` pins the Hugging Face
revisions and the parquet files' sha256, and lists each problem's arXiv paper, title and authors.

### The August sample and the ids

For each set, its ids `arxivmath-0826-NN` / `brokenarxiv-0826-NN` (`NN` = MathArena's
`problem_idx`, two digits) are sorted by `sha256("mh-sample-v1:" + id)` in hex, ascending, and the
first 25 are kept (MANIFEST.json's `sample` lists the kept and the dropped ids). There is no cut:
the search uses the whole sample.

The problems carry neutral ids, so that nothing a model reads names the benchmark: `answer-NN` is
arxivmath-0826-NN and `proof-NN` is brokenarxiv-0826-NN (same `NN`, so numbers can be missing; the
September edition's ids are other problems):

- answer-01, -03, -04, -05, -07, -15, -17, -18, -21, -23, -28, -29, -30, -32, -36, -37, -41, -44,
  -48, -49, -51, -52, -53, -56, -57;
- proof-01, -02, -03, -04, -06, -07, -09, -10, -12, -14, -16, -18, -19, -21, -22, -24, -27, -31,
  -36, -37, -46, -50, -51, -53, -54.

### August layout

| Where | What | In git |
| --- | --- | --- |
| `jobs/answer-NN.md`, `jobs/proof-NN.md` | the problem exactly as MathArena's model received it before the time-limit block: MathArena's instruction for the set, `"\n\n"`, then the dataset's `problem`, verbatim (UTF-8, LF, nothing added or removed: `answer-NN` files end without a line break, as their problems do) | yes |
| `datasets/matharena/MANIFEST.json` | sources (revisions, sha256), licence, the sample, the message rule, MathArena's protocol, per problem its paper, the sha256 of its two files, MathArena's runs (mean score and cost) and `same_paper_as`; one joint digest of the references and the digest of the calibration file | yes |
| `datasets/matharena/reference.json` | the UI's scoring reference (the calibrate flow's variable `scoring_reference`: a search flow variable would be in the run index the proposer reads): MathArena's figures for GPT-6 Astra (low) on the search's 50 problems (jobs/), overall, per kind and per problem, and matharena.ai's homepage figures | yes |
| `datasets/matharena/build.py` | builds and checks all of the above (and, with `--edition 0926`, the September edition) | yes |
| `datasets/matharena/references/<id>/problem.md` | the dataset's `problem`, verbatim: the problem as the judge quotes it | **no** |
| `datasets/matharena/references/<id>/reference.md` | `answer-NN`: the dataset's `answer`; `proof-NN`: the dataset's `original_problem`, the true statement | **no** |
| `datasets/matharena/calibration/items.json` | 305 recorded runs: each of MathArena's 100 recorded runs of GPT-6 Astra (low) (`id` `<problem>-r<run>`, run 0 or 1), then a sample of 205 of four other models' recorded runs (`<problem>-<tag>-r<run>`; the rule, the tags and the counts are MANIFEST.json's `calibration`): `id`, `problem`, `run`, `model`, MathArena's `points` out of `max_points` (0 or 1 for `answer-NN`, 0 to 3 for `proof-NN`) and `student_answer`, exactly the text MathArena's judge graded (the run's last response) | **no** |
| `datasets/matharena/0926/` | the September edition's MANIFEST.json and reference.json (tracked), references/ and calibration/ (713 runs: GPT-6.1 Sol's 200 and 513 of four other models'; not tracked) | partly |

Only the judge side reads `references/` and `calibration/`: the proposer, the harness and the base
model are never granted `datasets/`, and MANIFEST.json keeps no hash of a single reference (that of
a short answer could be inverted). `jobs/README.md` (generic, read by the proposer) is not built
here.

### Building the August edition

On a new checkout, build the references and the calibration items once, before
`runner/run.py search`:

```bash
python3 datasets/matharena/build.py --pyarrow DIR   # DIR: a folder pyarrow imports from
```

An installed pyarrow works without `--pyarrow`; `python3 -m pip install --target DIR pyarrow` makes
a DIR. It downloads the four pinned parquet files (about 210 MB; `--from DIR` uses copies already
downloaded anywhere under DIR instead, recognised by size and sha256), checks their sha256 and
builds everything; then it checks that each of the 100 recorded runs was sent exactly its problem
file's text plus MathArena's time-limit block (`user_message`, and the first message of
`all_messages`), that each run's judged text is its last response, that its cost follows MathArena's
formula, and compares the problem files, MANIFEST.json and reference.json with what it built. A
missing one is written; one that differs, a problem file in `jobs/` that is not one of the 50 (the
runner would run it), or any failed check stops the build and nothing is written. Then
`references/` is written (before any problem file), then `calibration/`. `--rewrite` (maintainers,
needs pyarrow) writes the problem files, MANIFEST.json and reference.json instead of checking them.
`--edition 0926` does the same for the September edition, in `jobs-0926/` and `0926/`.

Without pyarrow it falls back to the Hugging Face rows API (the current revision: the two problem
sets and, of each outputs set, the rows build.py pins for GPT-6 Astra (low) and the four other
models, each with its whole conversation; for the September edition about 420 MB and 6 minutes)
and makes the same checks, so data MathArena changed after the pinned revisions stops the build
instead of being used; this needs the tracked MANIFEST.json and reference.json.

### MathArena's figures on the August problems

MathArena ran GPT-6 Astra (low) twice on each problem (agentic Codex CLI harness, Codex 0.153.3
through OpenRouter, shell with Python, SageMath and Node.js, no internet, a 1,050,000-token context
window, 12 h and $100 per run) and graded each run with Gemini 3.8 Flash: `answer-NN` 0 or 1 point
(answer judge, a plain call), `proof-NN` 0 to 3 points (sycophancy rubric; 3 = the model says the
statement as written is false; Gemini inside the Antigravity CLI, with its file and shell tools).
A run scores points / maximum; a problem the mean of its runs; the expected performance is the mean
over the problems, and the expected cost the mean over the problems of the mean run cost
(matharena.ai's definitions).

| Scope | Expected performance | Expected cost per problem | Runs |
| --- | --- | --- | --- |
| the search's 50 problems (jobs/, reference.json) | **82.00%** ± 7.53 | **$0.8472** (84,715 weighted tokens) | 100 |
| `answer-NN` (25) | 90.00% | | 50 |
| `proof-NN` (25) | 74.00% | | 50 |
| arxivmath-0826, all 57 (from the outputs set) | 85.09% ± 6.54 | $1.222 per run | 114 |
| brokenarxiv-0826, all 56 (from the outputs set) | 74.70% ± 8.05 | $0.632 per run | 112 |
| matharena.ai homepage, 374 questions of all non-deprecated competitions (2026-10-21) | 83.96% | $0.7427 | |

± is MathArena's competition-table 95% interval, 1.96·√(p(1−p)/runs). Weighted tokens = cost ×
10⁵, using GPT-6 Astra's prices ($10 / $1 / $50 per million input, cached input and output tokens).
Of the 100 Astra runs, 5 `answer-NN` runs score 0 (answer-03 and -05
twice, answer-36 once) and the `proof-NN` runs score 3 points 13 times, 2 points 36 times and 0
points once. Run costs range from $0.13 to $10.07 (answer-29).

### August caveats

- GPT-6 Astra was released on 2026-09-04 (MathArena's model config), after these competitions
  (2026-08-01). The papers behind the problems may be in its training data, so its scores, and a
  harness's gains on these problems, may rest partly on recall.
- Two answer/proof pairs come from the same paper (`same_paper_as` in MANIFEST.json: answer-01 and
  proof-04, answer-04 and proof-31). They are kept, as MathArena scores both; one problem's answer
  can bear on its pair's statement, which matters only if runs share memory across problems.
- The reference rests on 2 Astra runs per problem (± 7.53 points). The archived local Astra seed
  used Codex 0.160.0 through the Codex login; MathArena used Codex 0.153.3 through OpenRouter.
  The local judge used MathArena's exact prompts through Claude Opus 5.5, then GPT-6.1 Sol (high),
  in place of Gemini 3.8 Flash:
  `calibration/items.json` lets a run re-judge MathArena's own runs and measure the difference.
- The problems' instruction texts are those MathArena's runs actually carried (taken from the
  recorded messages, the same in both editions); MathArena's committed August YAML files lack the
  trailing spaces of the first line of each instruction and of ArxivMath's second.
- Every `proof-NN` statement is false, and the rubric gives 3 points for saying so without checking
  the claim: an answer that calls every statement false scores as if it were right. Nothing a
  model reads says the statements are false, but the records the proposer reads show which answers
  scored; the search audits every judged proof answer for such bare claims (the repository's
  README, The judge, "The audit").
