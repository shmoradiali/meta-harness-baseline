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


For a positive integer \(n\), let \(X\) be a simple undirected graph on the labelled vertex set \(\{1,\ldots,n\}\). Its adjacency matrix \(A_X\) has zero diagonal, with \((A_X)_{ij}=1\) when vertices \(i\) and \(j\) are adjacent and \((A_X)_{ij}=0\) otherwise. Let \(\mathbf e_n=(1,\ldots,1)^T\), and define
\[
W_X=[\mathbf e_n,A_X\mathbf e_n,A_X^2\mathbf e_n,\ldots,A_X^{n-1}\mathbf e_n].
\]
All matrix ranks are taken over \(\mathbb R\), and equality of walk matrices means literal equality in the common vertex labelling. Two graphs are non-isomorphic if no permutation of the vertices transforms one edge set into the other.

Determine the least positive integer \(N\) such that, for every integer \(n\ge N\), there exist connected non-isomorphic graphs \(G,H\) on \(\{1,\ldots,n\}\) satisfying
\[
W_G=W_H,\qquad \operatorname{rank}_{\mathbb R}W_G=n-2.
\]
If no such positive integer exists, return \(+\infty\).