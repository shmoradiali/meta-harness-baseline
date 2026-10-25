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


A finite digraph \(D=(V,A)\) has a finite nonempty vertex set \(V\), no loops, and at most one arc from \(u\) to \(v\) for each ordered pair of distinct vertices; both opposite arcs are allowed. It is source-free if every vertex has at least one incoming arc. Let \(L(D)\) be the set of lengths of directed cycles in \(D\), where a directed cycle has no repeated vertices except its initial and final vertex and its length is its number of arcs. For an integer \(q\geq 2\), a \(q\)-kernel is a set \(Q\subseteq V\) such that no arc has both endpoints in \(Q\), and every vertex of \(D\) is reachable from some vertex of \(Q\) by a directed path of length at most \(q\). Paths of length zero are allowed. For every integer \(q\geq 2\) and every finite source-free digraph \(D\), there exists a \(q\)-kernel \(Q\) of \(D\) satisfying
\[
|Q|\leq\left(\max_{\ell\in L(D)}\frac{\lceil \ell/(q+1)\rceil}{\ell}\right)|V(D)|.
\]
Here \(\lceil x\rceil\) is the least integer at least \(x\); the set \(L(D)\) is nonempty for every finite nonempty source-free digraph.
