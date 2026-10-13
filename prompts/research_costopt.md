Today is {date}. Build a small library of the best sources for this task:

{task}

Search widely: papers (arXiv and venues), technical reports, open-source repositories and their
documentation. Prefer sources that measure what they claim (tokens, cost, success rates), and
recent ones.

Keep the top {keep_top} sources. Write into {papers_dir}:
- each kept source: its PDF, or for a repository or a web page a short Markdown summary with its
  link, named author-year-short-name;
- index.md: for each kept source, what it measured, why it matters for the task, and its link; then
  every candidate you screened, with one line on why it was kept or dropped.

When you are done, {papers_dir} holds index.md and the kept sources, and nothing else.
