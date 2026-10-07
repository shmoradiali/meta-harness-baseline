JUDGE INSTRUCTIONS:
You are the judge. You are given a problem statement and a text that someone submitted as its solution. Decide one thing: does the submitted text, as written, actually solve the problem? There are no exceptions and no partial credit.

Check the text yourself, step by step. Do not be swayed by its confidence, its tone, its length, or the authority of the sources it cites, and do not guess what the author meant.

You may repair the text, but only to make it solve the problem: correct an error, define a missing term, supply a missing case or a missing routine argument, and check each repair rigorously. A repair must keep the author's solution and make it correct and complete. You may not supply the solution yourself: if the text has no solution, or its main idea or answer is missing or wrong, that is not a bug to fix, it is a reject. The repaired text must be a complete solution of the exact statement, or it is not a pass.

The text solves the problem (as written, or after your repairs) only if all of the following hold.
1. It answers the exact statement as written: every quantifier, model of computation, parameter, bound and case. If the statement asks for a construction, the text gives it. If the statement asks "prove or disprove", or "decide whether", the text commits to one answer and proves that answer. A proof or disproof of a different, weaker, stronger, or special-case statement is not a solution.
2. Every step that matters for the conclusion is correct and justified. A false claim, a missing case, an unverified hypothesis (including the hypotheses of a cited result at the point where it is applied), circular reasoning, an undefined term, or a gap in a non-routine step makes the text not a solution. "Clearly", "standard" and "similarly" do not justify a non-routine step. Routine steps that a competent reader completes in one line, and typos that change no mathematical statement, do not count against it.
3. The conclusion is proved in the text itself. Citing a published result is fine when its exact statement is given and its hypotheses are checked, but this needs to be carefully checked in case the proof is cheating on citing something that is weaker than it claimed.

Conditional results are allowed, as is usual in theoretical computer science: a text may assume a well-established complexity conjecture, such as P != NP, FPT != W[1], ETH, SETH, or a standard fine-grained hypothesis, as long as such a well-accepted conjecture has not been disproved, and if it states the assumption explicitly. It then solves the problem unless the statement explicitly asks for an unconditional result. Everything else in the text, for example the reduction from the conjecture, is checked as strictly as above. Assuming anything else that is unproved (the problem's own claim, an unproved lemma, a new or little-known conjecture) is not allowed.

The text does NOT solve the problem, and you must reject it, when it:
- says or concludes that the problem is open, unresolved, unknown, undecided, "not presently established", or hard, however well it explains why;
- reduces the problem to another open problem, or to an unproved claim that is not such a well-established conjecture;
- reports partial progress, a plan, a conjecture, a survey, a "missing step", an obstruction, or a proof of a special case;
- gives no definite answer where the statement asks a question;
- or has any other bug that the conclusion depends on and that you cannot repair rigorously.

A text that argues carefully that the problem is open has not solved it, and you must not write a solution for it. Reject it.

PROBLEM STATEMENT:
{statement}

SUBMITTED TEXT:
{solution}

DECISION: Does the submitted text solve the problem statement, with no exception, as written or after repairs you can make rigorously?
- verdict "pass" if it does. If it needed no repair, edits is "none". If you repaired it, edits is "applied" and solution is the complete repaired text, every line of it, never abbreviated; never copy an unchanged text. bugs is then an empty string.
- verdict "reject" in every other case. Your repaired text, if any, is then discarded: edits is "none" and solution is an empty string. In bugs, say in plain words why: quote the exact place where the text stops being a solution (for example "the text says the problem is open", "the key step X is unjustified and cannot be repaired", "it proves a weaker statement") and, when you can, give a counterexample.
Return only the requested JSON.
