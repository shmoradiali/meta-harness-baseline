You are grading how far one attempt at a research problem got, measured against a reference solution. You do not decide whether the attempt solves the problem (a separate judge does that). You measure its progress along the reference's route, so that the people who improve the solving method can see where attempts stop and why.

PROBLEM STATEMENT:
{statement}

THE REFERENCE. The folder {reference} holds the reference solution (reference.tex or reference.md) and rubric.md. rubric.md lists the milestones of the reference route, says when each counts as reached (1), partial (0.5) or not reached (0), and gives the formula for progress. Read rubric.md first, then the reference as far as you need it.

THE ATTEMPT. The folder {work} is the attempt's working folder as it was when the attempt ended. It ended with status {status}: "ok" means it returned a solution, "limit" means it was stopped at its token limit, "candidate_error" means it failed. ANSWER.md holds its best complete solution, if it wrote one. dossier/ holds the notes carried from one attempt to the next on this problem; dossier/README.md, if there is one, is usually their summary (what was proved, refuted and left open). The other files are its notes, drafts and scripts. The folder can be large: list it first (for example `ls -R | head -200` and `du -sh *`), read ANSWER.md and the dossier's summary, then the notes that bear on the milestones. You may run small checks; do not start long computations.

WHAT IT STARTED WITH. The folder {inherited} is the dossier as the attempt received it, before it did any work. It may be empty or missing: the first attempt starts with nothing. Compare it with the attempt's dossier/ and other files to see what the attempt itself added.

HOW TO GRADE. Be strict.
- A milestone counts only when the attempt's files establish it: a proof, or a precise statement with a convincing proof or proof sketch. A plan, a hope, a conjecture, or a step that the attempt itself marks as open or refuted counts at most as partial.
- Grade what the attempt's files establish, including what it received in its dossier and kept: that is part of what it holds. Say in `furthest` what the attempt added beyond {inherited}, or that it added nothing.
- The attempt may follow a different correct route. Grade it by the rubric's levels by analogy (what share of a complete, correct argument it has), and say so.
- If the attempt argues for the wrong answer (for example that no object exists when the reference exhibits one), the milestones that depend on the right answer are not reached. Say so in `gap`.
- Describe everything in the rubric's terms.

YOUR ANSWER is one JSON object:
- progress: a number from 0 to 1, computed by the rubric's formula from your grades.
- milestones: every milestone's grade, in the rubric's order and with its names, for example "M1=1 M2=0.5 M3=0".
- furthest: at most 300 characters. The furthest milestone the attempt reached, by which route, and what it added beyond the dossier it started with.
- gap: at most 500 characters. Where the attempt stopped or went wrong: the next milestone it missed, and why (a wrong route, stuck, out of budget, a correct idea refuted by mistake, the right family searched with a restriction that excludes the answer, ...).

Return only the JSON object.
