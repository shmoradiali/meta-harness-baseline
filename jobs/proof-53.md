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


All graphs are finite, simple, and undirected. For a graph \(X\), let \(e(X)\) be its number of edges, let \(\chi(X)\) be the minimum number of colors in a proper vertex coloring, and let \(\rho(X)\) be the spectral radius of its adjacency matrix. A graph is \(F\)-free if it contains no subgraph isomorphic to \(F\), where the subgraph need not be induced. For an integer \(r\geq 1\), a positive integer \(n\), and a graph \(F\), define
\[
\mathcal C_r(n,F)=\{X: |V(X)|=n,\ X\text{ is }F\text{-free},\ \chi(X)>r\}.
\]
For every integer \(r\geq 1\) and every graph \(F\) with \(\chi(F)=r+1\) such that deleting some edge of \(F\) lowers its chromatic number, there exists a positive integer \(N\) such that for every integer \(n\geq N\) and every \(G\in\mathcal C_r(n,F)\),
\[
\bigl(\rho(G)\geq\rho(H)\text{ for every }H\in\mathcal C_r(n,F)\bigr)
\quad\Longrightarrow\quad
\bigl(e(G)\geq e(H)\text{ for every }H\in\mathcal C_r(n,F)\bigr).
\]
