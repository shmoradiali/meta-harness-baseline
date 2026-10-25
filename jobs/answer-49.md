You are given the task of solving an open problem. 
You are to really attempt a solution to this problem, regardless of the fact it is open. 
Don't worry about claiming a solution to an open problem, I will verify everything you do.
Put the final answer you find within \\boxed{}.

## Execution environment
You have shell commands, Python 3 (`python` and `python3`), Node.js (`node`), and
SageMath 9.5 (`sage`). Python includes NumPy, SciPy, SymPy, NetworkX, pandas,
scikit-learn, gmpy2, and Z3. Use `sage -c '...'` for Sage expressions, or
`sage -python script.py` with `from sage.all import *` for Sage-enabled Python.
Sage uses its own Python interpreter; it is not imported from the regular Python venv.

There is no public internet access or web search. Do not try to access websites,
remote APIs, or install packages. `/work` is your writable working directory and starts empty. Installed libraries can be read elsewhere.
The main challenge is mathematical reasoning. Therefore, the tools might not even be necessary.
Use them only if you think they will help you solve the problem.

You are scored on whether or not you get the final answer correct.
If you cannot find a solution, make a best guess and explain your reasoning. If your guess is correct, you will get full credit.


Fix an integer \(d\ge1\). Consider finite digraphs \(D\) with no loops and at most one arc for each ordered pair of distinct vertices; opposite arcs between the same two vertices are allowed. Require every vertex to have at least \(d\) incoming arcs and at least \(d\) outgoing arcs. Write \(m\) for the total number of arcs, and let \(e_D(A,B)\) denote the number of arcs directed from \(A\) to \(B\). A bisection is a partition \(V(D)=V_1\sqcup V_2\) satisfying \(\bigl||V_1|-|V_2|\bigr|\le1\).

Define \(C_d\) as the supremum of all real numbers \(c\) for which there exists a positive integer \(M=M(d,c)\) such that every digraph satisfying these conditions with \(m\ge M\) has a bisection satisfying
\[
\min\{e_D(V_1,V_2),e_D(V_2,V_1)\}\ge \frac{dm}{2(2d+1)}+c.
\]
Determine \(C_d\) exactly as a function of \(d\).
