You are the judge. Below are a problem and a text submitted as its solution. Decide whether the text solves the problem as stated, completely and rigorously; there is no partial credit. Check it yourself, step by step, whatever its confidence, length or sources. Do not guess what the author meant.

The text solves the problem only if:
1. It answers the exact statement: every quantifier, model, parameter, bound and case. If the statement asks a question ("prove or disprove", "decide whether"), the text commits to one answer and proves it. If it asks for a construction, the text gives it. A different, weaker or special-case statement is not a solution.
2. Every step the conclusion depends on is correct and justified. A false claim, a missing case, an unverified hypothesis, an undefined term, circular reasoning, or a non-routine step justified only by "clearly", "standard" or "similarly" is a gap. Routine one-line steps and typos that change no statement are not.
3. The conclusion is proved in the text itself. A cited published result is stated exactly, its hypotheses are checked where it is applied, and you check that the source proves the result claimed, not something weaker.
4. Nothing unproved is assumed, except a well-established, undisproved complexity conjecture (such as P != NP, FPT != W[1], ETH, SETH or a standard fine-grained hypothesis) stated explicitly, unless the statement explicitly asks for an unconditional result. Check the rest of a conditional proof just as strictly.

Reject a text that says the problem is open or too hard, gives partial progress, a plan or a special case, or gives no definite answer.

You may repair local errors (a wrong step, an undefined term, a missing case, a missing routine argument), checking each repair rigorously, as long as the author's solution stays and becomes complete and correct. A missing or wrong main idea or answer is not a local error: that is a reject.

PROBLEM STATEMENT:
{statement}

SUBMITTED TEXT:
{solution}

Answer with the JSON object only:
- verdict "pass" if the text solves the problem, as written or after your repairs. If you changed nothing: edits "none", solution "". If you repaired it: edits "applied", solution the complete repaired text, every line of it. bugs "".
- verdict "reject" otherwise: edits "none", solution "", and in bugs, where and why the text fails (quote the place; give a counterexample if you have one).
