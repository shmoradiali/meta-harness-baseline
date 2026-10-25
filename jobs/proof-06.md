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


Let \(\mathbb{R}\) have its usual topology, and let
\[
B=\{U\subseteq\mathbb{R}:U=\operatorname{int}_{\mathbb{R}}(\operatorname{cl}_{\mathbb{R}}U)\},
\]
ordered by inclusion, where \(\operatorname{int}_{\mathbb{R}}\) and \(\operatorname{cl}_{\mathbb{R}}\) denote interior and closure in \(\mathbb{R}\). A nonempty family \(D\subseteq B\) is directed if for every \(U,V\in D\) there is \(W\in D\) with \(U\cup V\subseteq W\). Its supremum in \(B\) is
\[
\bigvee D=\operatorname{int}_{\mathbb{R}}\operatorname{cl}_{\mathbb{R}}\Bigl(\bigcup_{U\in D}U\Bigr).
\]
Equip \(B\) with the Scott topology \(\sigma\): a subset \(\mathcal{O}\subseteq B\) is open if it is upward closed under inclusion and, for every directed \(D\subseteq B\), membership \(\bigvee D\in\mathcal{O}\) implies \(D\cap\mathcal{O}\ne\varnothing\). A nonempty \(\sigma\)-closed subset \(F\subseteq B\) is irreducible if, for all \(\sigma\)-closed subsets \(C_0,C_1\subseteq B\), the inclusion \(F\subseteq C_0\cup C_1\) implies \(F\subseteq C_0\) or \(F\subseteq C_1\). For every nonempty irreducible \(\sigma\)-closed subset \(F\subseteq B\), there exists a unique \(U\in B\) such that
\[
F=\operatorname{cl}_{\sigma}\{U\},
\]
where \(\operatorname{cl}_{\sigma}\) denotes closure in \((B,\sigma)\).
