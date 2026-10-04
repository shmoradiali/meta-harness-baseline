CRITIC INSTRUCTIONS:
{instructions}

STATEMENT:
{statement}

CANDIDATE PROOF:
{solution}

DECISION: Fix every bug you can fix rigorously here: correct errors, define missing terms, supply missing cases and arguments, and check each fix. A bug you cannot fix rigorously here is critical.
- verdict "reject" only if a critical bug remains. Your corrected text is then discarded, so list in bugs every bug you found: its exact location (quote it), why it breaks the argument (give a counterexample when you can), and, for each bug you fixed, the exact fix. Return edits "none" and an empty solution.
- verdict "pass" if the proof has no bug or you fixed all of them; bugs is then empty.
- edits: "none" if you changed nothing; "applied" if you fixed at least one bug.
- solution: when edits is "applied", the complete corrected proof, every line of it, never abbreviated; otherwise an empty string. Never copy an unchanged proof.
Return only the requested JSON.
