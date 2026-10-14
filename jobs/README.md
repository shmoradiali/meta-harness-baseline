# Problem set

The current folder contains the ten reviewed jobs prepared on 2026-10-14. Use
`workflows/workflow.costopt-top10.yaml` for their next run. It calibrates every exact statement
three times before evolution, supplies no reference answers, and has not been launched.

Put the problems here, one file per problem. Every evaluation takes all the problems in this
folder as they are when it starts (the workflow file's `folders.problems`).

- One file per problem: `jobs/<id>.md`, `jobs/<id>.txt`, `jobs/<id>.tex`, or `jobs/<id>`
  (a file whose name has no `.`, such as `01_det_par_reach`). The file name without its
  extension is the problem's id.
- The file content is the exact statement, as the base models will read it (UTF-8 text;
  Markdown and LaTeX are fine).
- Ignored: this README, names that start with `.` or `_` (rename a problem to `_p3.md` to
  park it), other extensions, and subfolders.
- Left out with a warning: a link, a file that is not UTF-8 text, an empty statement, and a
  second file with the same id (or an id that differs only in case).

The problems may change between rounds of a run: each round's `evaluation/items.json` records
the problems it had, and a warning lists what was added, removed or changed.

## Reference answers (optional)

For workflows that explicitly grant reference answers, put them in `answers/` under the same id: a file
`answers/<id>.md` (any extension, or none) or a folder `answers/<id>/`. Only the proposer reads
answers; the harness, the base models and the judge never see them. The prepared top-ten workflow
does not grant this access and uses an empty answer directory.

## Check and run

```bash
.venv/bin/python -B runner/run.py check --config workflows/workflow.costopt-top10.yaml   # no model call
.venv/bin/python -B runner/run.py search --config workflows/workflow.costopt-top10.yaml  # the paid run
```

Your problems and answers stay private: git ignores everything in `jobs/` and `answers/`
except this README and the `.gitkeep` files.
