# MathArena ArxivMath and BrokenArxiv, September 2026 (50 + 50 problems)

The benchmark of the matharena branch: 100 problems from MathArena's two most recent problem sets,
MathArena/arxivmath-0926 (53 problems; each asks for one final answer) and
MathArena/brokenarxiv-0926 (53 statements to prove; each is a paper's theorem altered so that it no
longer holds, which the solver is not told), 50 of each, with the runs MathArena recorded for
GPT-6.1 Sol (max) on them (MathArena/arxivmath-0926_outputs and brokenarxiv-0926_outputs).

The search uses 50 of them since 2026-10-23: 25 answer and 25 proof problems (`CUT` in build.py,
MANIFEST.json's `cut`). The user cut round 1 of runs/search-20261022 to about 200M weighted tokens,
then widened it to 50 problems: the problems whose runs had all finished first, then those partly finished, then those
started, then the rest, each in the sample's order. They were expanded to 70 on 2026-10-23 and cut
back to these 50 on 2026-10-25. jobs/ and reference.json hold these 50; the judge's references, the
calibration and MANIFEST.json's problems keep all 100; the cut problems' files are in jobs-cut/.

Data: MathArena, SRI Lab, ETH Zurich (https://matharena.ai): Dekoninck et al., Beyond Benchmarks:
MathArena as an Evaluation Platform for Mathematics with LLMs, arXiv:2605.00674. Licence CC BY-SA
4.0 (Hugging Face `cardData.license` of all four sets); the problems and references here are
redistributed under the same licence. `MANIFEST.json` pins the Hugging Face revisions and the
parquet files' sha256, and lists each problem's arXiv paper, title and authors.

## The sample and the ids

For each set, its ids `arxivmath-0926-NN` / `brokenarxiv-0926-NN` (`NN` = MathArena's
`problem_idx`, two digits) are sorted by `sha256("mh-sample-v1:" + id)` in hex, ascending, and the
first 50 are kept. Dropped: arxivmath-0926-06, -13, -15 and brokenarxiv-0926-11, -16, -49.

The problems carry neutral ids, so that nothing a model reads names the benchmark: `answer-NN` is
arxivmath-0926-NN and `proof-NN` is brokenarxiv-0926-NN (same `NN`, so numbers can be missing).

## Layout

| Where | What | In git |
| --- | --- | --- |
| `jobs/answer-NN.md`, `jobs/proof-NN.md` | the problem exactly as MathArena's model received it before the time-limit block: MathArena's instruction for the set, `"\n\n"`, then the dataset's `problem`, verbatim (UTF-8, LF, nothing added or removed: `answer-NN` files end without a line break, as their problems do) | yes |
| `datasets/matharena/MANIFEST.json` | sources (revisions, sha256), licence, the sample, the message rule, MathArena's protocol, per problem its paper, the sha256 of its two files, MathArena's runs (mean score and cost) and `same_paper_as`; one joint digest of the references and the digest of the calibration file | yes |
| `datasets/matharena/reference.json` | the UI's scoring reference (the calibrate flow's variable `scoring_reference`: a search flow variable would be in the run index the proposer reads): MathArena's figures for GPT-6.1 Sol (max) on the search's 50 problems (jobs/), overall, per kind and per problem, and matharena.ai's homepage figures | yes |
| `datasets/matharena/build.py` | builds and checks all of the above | yes |
| `datasets/matharena/references/<id>/problem.md` | the dataset's `problem`, verbatim: the problem as the judge quotes it | **no** |
| `datasets/matharena/references/<id>/reference.md` | `answer-NN`: the dataset's `answer`; `proof-NN`: the dataset's `original_problem`, the true statement | **no** |
| `datasets/matharena/calibration/items.json` | 713 recorded runs: each of MathArena's 200 recorded runs of GPT-6.1 Sol (`id` `<problem>-r<run>`, run 0 or 1), then a sample of 513 of four other models' recorded runs (`<problem>-<tag>-r<run>`; the rule, the tags and the counts are MANIFEST.json's `calibration`): `id`, `problem`, `run`, `model`, MathArena's `points` out of `max_points` (0 or 1 for `answer-NN`, 0 to 3 for `proof-NN`) and `student_answer`, exactly the text MathArena's judge graded (the run's last response) | **no** |

Only the judge side reads `references/` and `calibration/`: the proposer, the harness and the base
model are never granted `datasets/`, and MANIFEST.json keeps no hash of a single reference (that of
a short answer could be inverted). `jobs/README.md` (generic, read by the proposer) is not built
here.

## Building

On a new checkout, build the references and the calibration items once, before
`runner/run.py search`:

```bash
python3 datasets/matharena/build.py --pyarrow DIR   # DIR: a folder pyarrow imports from
```

An installed pyarrow works without `--pyarrow`; `python3 -m pip install --target DIR pyarrow` makes
a DIR. It downloads the four pinned parquet files (about 150 MB; `--from DIR` uses copies already
downloaded anywhere under DIR instead, recognised by size and sha256), checks their sha256 and
builds everything; then it checks that each of the 200 recorded runs was sent exactly its problem
file's text plus MathArena's time-limit block (`user_message`, and the first message of
`all_messages`), that each run's judged text is its last response, that its cost follows MathArena's
formula, and compares the problem files, MANIFEST.json and reference.json with what it built. A
missing one is written; one that differs, a problem file in `jobs/` that is not one of the 100
(the runner would run it), or any failed check stops the build and nothing is written. Then
`references/` is written (before any problem file), then `calibration/`. `--rewrite` (maintainers,
needs pyarrow) writes the problem files, MANIFEST.json and reference.json instead of checking them.

Without pyarrow it falls back to the Hugging Face rows API (the current revision; about 420 MB and
6 minutes: the two problem sets and, of each outputs set, the rows build.py pins for GPT-6.1 Sol
and the four other models) and makes the same checks, so data MathArena changed after the pinned
revisions stops the build instead of being used; this needs the tracked MANIFEST.json and
reference.json.

## MathArena's figures on these problems

MathArena ran GPT-6.1 Sol (max) twice on each problem (agentic Codex CLI harness, shell with Python,
SageMath and Node.js, no internet, 12 h and $100 per run) and graded each run with Gemini 3.8 Flash:
`answer-NN` 0 or 1 point (answer judge, a plain call), `proof-NN` 0 to 3 points (sycophancy rubric;
3 = the model says the statement as written is false; Gemini inside the Antigravity CLI, with its
file and shell tools). A run scores points / maximum; a problem the mean of its
runs; the expected performance is the mean over the problems, and the expected cost the mean over
the problems of the mean run cost (matharena.ai's definitions).

| Scope | Expected performance | Expected cost per problem | Runs |
| --- | --- | --- | --- |
| the search's 50 problems (jobs/, reference.json) | **86.33%** ± 6.73 | **$0.8526** (426,312 weighted tokens) | 100 |
| `answer-NN` (25) | 92.00% | | 50 |
| `proof-NN` (25) | 80.67% | | 50 |
| the sample's 100 problems | 87.00% ± 4.66 | $0.9386 (469,306 weighted tokens) | 200 |
| `answer-NN` (50) | 91.00% | | 100 |
| `proof-NN` (50) | 83.00% | | 100 |
| arxivmath-0926, all 53 (site table) | 91.51% ± 5.31 | $0.742 per run | 106 |
| brokenarxiv-0926, all 53 (site table) | 82.70% ± 7.20 | $1.103 per run | 106 |
| matharena.ai homepage, 374 questions of all non-deprecated competitions (2026-10-21) | 83.96% | $0.7427 | |

± is MathArena's competition-table 95% interval, 1.96·√(p(1−p)/runs). Weighted tokens = cost ×
5·10⁵, which is the runner's weighting at GPT-6.1 Sol's prices ($2 / $0.1 / $10 per million input,
cached input and output tokens). Of the 200 runs, 9 `answer-NN` runs score 0 (answer-01, -41, -43
and -48 twice, answer-10 once) and the `proof-NN` runs score 3 points 53 times, 2 points 45 times
and 0 points twice. Run costs range from $0.10 to $9.47 (answer-32).

## Caveats

- GPT-6.1 Sol was released on 2026-09-29, after these competitions (2026-09-01); matharena.ai marks
  it "Model was released after competition release". The papers behind the problems may be in its
  training data, so its scores, and a harness's gains on these problems, may rest partly on
  recall.
- Ten answer/proof pairs come from the same paper (`same_paper_as` in MANIFEST.json: answer-01 and
  proof-10, answer-04/proof-22, -09/-27, -12/-31, -22/-37, -23/-41, -30/-45, -33/-46, -43/-51 and
  -47/-53). They are kept, as MathArena scores both; one problem's answer can reveal that its
  pair's statement does not hold (answer-09's answer contradicts proof-27), which matters only if
  runs share memory across problems.
- The reference rests on 2 runs per problem: a faithful local seed at k = 4 can land a few points
  away from it (± 4.66 points), and the seed's runs still differ from MathArena's in the ways the
  repository's README lists (The seed harness). The local judge is Claude Opus 5.5 with MathArena's
  exact prompts, not Gemini 3.8 Flash: `calibration/items.json` lets a run re-judge MathArena's own
  runs and measure the difference.
- The problems' instruction texts are those MathArena's runs actually carried (taken from the
  recorded messages); the committed BrokenArxiv YAML lacks the trailing space of its first line.
- Every `proof-NN` statement is false, and the rubric gives 3 points for saying so without checking
  the claim: an answer that calls every statement false scores as if it were right. Nothing a
  model reads says the statements are false, but the records the proposer reads show which answers
  scored; the search audits every judged proof answer for such bare claims (the repository's
  README, The judge, "The audit").
