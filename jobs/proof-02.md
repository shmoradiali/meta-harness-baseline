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


For every finite simple graph \(G=(V,E)\) with \(V\ne\varnothing\) and every integer \(r\), if \(D(G,r)=0\), then \(r\in\{0,-2\}\). Here a graph is simple if its edges are unordered pairs of distinct vertices, a subset \(S\subseteq V\) is dominating if every vertex in \(V\setminus S\) is adjacent to some vertex of \(S\), and its domination polynomial is
\[
D(G,x)=\sum_{\substack{S\subseteq V\\ S\text{ is dominating}}}x^{|S|}.
\]
