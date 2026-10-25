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


Let \(\Omega\) be a finite set, and let \(\operatorname{Sym}(\Omega)\) denote its group of permutations. A subgroup \(G\leq\operatorname{Sym}(\Omega)\) is primitive if it is transitive and the only partitions of \(\Omega\) preserved by \(G\) are the partition into singletons and the partition with one part. For \(S\subseteq\Omega\), define its pointwise stabiliser by \(G_{(S)}=\{g\in G:g(s)=s\text{ for every }s\in S\}\). A base is a subset \(S\) with \(G_{(S)}=\{1\}\), and the base size \(b(G)\) is the minimum cardinality of a base. Suppose that \(G\leq\operatorname{Sym}(\Omega)\) is primitive and \(b(G)=2\). Define the simple graph \(\Sigma(G)\) on \(\Omega\) by joining distinct vertices \(x,y\) exactly when \(G_{(\{x,y\})}=\{1\}\). Then, for every \(\alpha,\beta\in\Omega\), there exists a vertex of \(\Sigma(G)\) adjacent to both \(\alpha\) and \(\beta\).
