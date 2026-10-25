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


For every positive integer \(t\) and every finite simple undirected graph \(G=(V,E)\) with \(\chi(G)\ge t\), there exists an ordered tuple \((T_1,\ldots,T_t)\) of nonempty connected subgraphs of \(G\) having pairwise disjoint vertex sets and satisfying
\[
\forall\,1\le i<j\le t\quad\forall\,v\in V(T_j)\quad\exists\,u\in V(T_i)\quad \{u,v\}\in E.
\]
Here \(\chi(G)\) is the minimum number of colors needed to color the vertices of \(G\) so that adjacent vertices receive different colors, and \(V(T_i)\) denotes the vertex set of \(T_i\). A subgraph is connected if every two of its vertices are joined by a path within that subgraph; a one-vertex subgraph is connected.
