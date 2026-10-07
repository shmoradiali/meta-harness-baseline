JUDGE INSTRUCTIONS:
{instructions}

PROBLEM STATEMENT:
{statement}

SUBMITTED TEXT:
{solution}

DECISION: Does the submitted text solve the problem statement, with no exception, as written or after repairs you can make rigorously?
- verdict "pass" if it does. If it needed no repair, edits is "none". If you repaired it, edits is "applied" and solution is the complete repaired text, every line of it, never abbreviated; never copy an unchanged text. bugs is then an empty string.
- verdict "reject" in every other case. Your repaired text, if any, is then discarded: edits is "none" and solution is an empty string. In bugs, say in plain words why: quote the exact place where the text stops being a solution (for example "the text says the problem is open", "the key step X is unjustified and cannot be repaired", "it proves a weaker statement") and, when you can, give a counterexample.
Return only the requested JSON.
