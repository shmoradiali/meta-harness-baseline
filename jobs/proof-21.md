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


For every integer \(d\geq 1\) and every nonempty set \(X\subseteq\{0,1\}^d\), the following holds. Let \(P=\operatorname{conv}(X)\subseteq\mathbb{R}^d\), where \(\operatorname{conv}(X)\) is the set of all convex combinations of points of \(X\). A face of \(P\) means a set on which some linear functional on \(\mathbb{R}^d\) attains its maximum over \(P\). Let \(V(P)\) be the set of zero-dimensional faces, identified with their points, and let \(E(P)\) be the set of unordered pairs \(\{u,v\}\) of distinct vertices for which the segment \([u,v]\) is a one-dimensional face of \(P\). Every subset \(S\subseteq V(P)\) satisfying \(1\leq |S|\leq |V(P)|/2\) satisfies
\[
\left|\left\{\{u,v\}\in E(P):|\{u,v\}\cap S|=1\right\}\right|\geq |S|.
\]
