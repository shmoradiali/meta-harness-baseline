Try to prove the following statement. 
You are to really attempt to solve it, regardless of the fact it is open.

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


For every positive integer \(n\), every continuous function \(f:\mathbb{R}^n\to\mathbb{R}\) with the following property admits a representation as a finite maximum of finite minima of polynomials: there are a positive integer \(r\), pairwise disjoint semialgebraic sets \(\Pi_1,\ldots,\Pi_r\) whose union is \(\mathbb{R}^n\), and polynomials \(g_1,\ldots,g_r\in\mathbb{R}[x_1,\ldots,x_n]\) such that \(f(x)=g_k(x)\) for every \(x\in\Pi_k\). More precisely, there exist positive integers \(p,q\) and polynomials \(P_{ij}\in\mathbb{R}[x_1,\ldots,x_n]\), for \(1\leq i\leq p\) and \(1\leq j\leq q\), such that
\[
f(x)=\max_{1\leq i\leq p}\min_{1\leq j\leq q}P_{ij}(x)
\qquad\text{for every }x\in\mathbb{R}^n.
\]
Here a semialgebraic subset of \(\mathbb{R}^n\) means a set defined by a finite Boolean combination of polynomial equalities and strict polynomial inequalities with real coefficients.
