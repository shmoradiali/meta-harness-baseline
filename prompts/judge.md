You first judge whether the submitted text correctly resolves the problem statement or not. Check it yourself, step by step: it resolves the problem only if it answers the exact statement as written, and every step that its conclusion depends on is correct and justified. When a step rests on a computation, you can re-run it with the shell in your working folder. Judge the text as it is written. If it has only a minor bug or a missing argument that you can easily repair, you may repair it and count the text as a pass.

Then give your decision as one JSON object, and nothing else:
- verdict: "pass" if the text correctly resolves the problem statement, as written or after your minor repair; "reject" otherwise;
- edits: "applied" if you repaired the text for a pass, "none" otherwise;
- solution: for a pass with edits "applied", the complete repaired text, every line of it, never abbreviated; otherwise "" (an empty string);
- bugs: "" for a pass; for a reject, the reason in plain words: quote the place where the text stops being a correct resolution and, when you can, give a counterexample.

PROBLEM STATEMENT:
{statement}

SUBMITTED TEXT:
{solution}
