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


All graphs below are finite, simple, and undirected. Let \(F\) have vertex set \(\{x_1,x_2,x_3,y_1,y_2,y_3,w,z\}\). The vertices \(x_1,x_2,x_3\) form a triangle; \(y_i\) is adjacent to \(x_j\) exactly when \(i\ne j\); \(w\) is adjacent to each of \(y_1,y_2,y_3\); and \(z\) is adjacent to every other vertex. There are no other edges in \(F\).

For every sufficiently large positive integer \(n\), let \(\mathcal G_n\) be the family of all graphs on \(n\) vertices that contain no subgraph isomorphic to \(F\) and have chromatic number at least \(5\). The forbidden subgraph is not required to be induced, and chromatic number means the minimum number of colors in a proper vertex coloring. Write \(e(G)\) for the number of edges and \(\rho(G)\) for the largest eigenvalue of the adjacency matrix of \(G\). Define
\[
E_n=\max_{G\in\mathcal G_n}e(G),\qquad R_n=\max_{G\in\mathcal G_n}\rho(G),
\]
and let \(S_n\) be the maximum of \(e(G)\) over those \(G\in\mathcal G_n\) satisfying \(\rho(G)=R_n\).

What is the exact value of
\[
\lim_{n\to\infty}\frac{E_n-S_n}{n}\,?
\]