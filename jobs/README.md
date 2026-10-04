# Problem set

Put the problems to evaluate here, one file per problem. By default every round evaluates
every problem in this folder (`benchmark.batch_size: 0` in `workflows/workflow.yaml`).

- One file per problem: `jobs/<id>.md`, `jobs/<id>.txt`, `jobs/<id>.tex` (the extension in
  any case), or `jobs/<id>`: a file whose name has no `.` at all, such as
  `01_det_par_reach`.
- The file name without its extension (the whole name, for a file without one) is the
  problem id. Use short plain ids such as `p1`, `sparse-cut-lower-bound` or
  `03_dirmincut`; the id names the problem in `memory/` and `answers/`.
- The file content is the exact statement, as the students will read it (UTF-8 text;
  Markdown and LaTeX are fine). It must not be empty; a file that is not UTF-8 text is an
  error that names it.
- Ignored: this README (a file named `README`, any case, with or without an extension), any
  name starting with `.` or `_` (rename a problem to `_p3` or `_p3.md` to park it), other
  extensions (`p1.v2`, `notes.pdf`), subfolders, and editor or system leftovers: names
  ending in `~`, starting with `#` or holding a control character (macOS's `Icon` file).
  `run.py check` lists the ignored names.
- Two files with the same id (`p1.md` and `p1.txt`, or `p1` and `p1.md`), ids that differ
  only in case, and symbolic links are errors: copy the file in instead of linking it.

## Reference answers (optional)

If you have an answer to a problem, put it in `answers/` under the same id:

- `answers/<id>.md`, `answers/<id>.txt` or `answers/<id>.tex` (any extension works; a
  suffix of digits only is part of the name, so `answers/1.5` belongs to problem `1.5`),
- `answers/<id>`, a file without an extension, or
- a folder `answers/<id>/` with any files (a proof, a strong model's trajectory, notes).

Only the proposer reads answers. It compares the harness's trajectories with them to see
where the students went wrong and what could be cheaper. The harness, the students and
the judge never see them. A problem without an answer is evaluated the same way.

## Check and run

```bash
.venv/bin/python run.py check     # prints the problem count; no model calls
.venv/bin/python run.py search    # the paid run
```

The problem set is part of a run's identity: after adding, editing, renaming or removing a
problem, start a new run (a new `search.run_dir`); `--resume` refuses a changed set and
names the files that changed. Answers are not: you may add or correct them between rounds
(for example while a run is paused), and the next proposal reads the new ones.

Your problems and answers stay private: git ignores everything in `jobs/` and `answers/`
except this README and the `.gitkeep` files.
