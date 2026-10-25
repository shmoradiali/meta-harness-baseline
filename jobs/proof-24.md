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


A topological space is \(T_0\) if any two distinct points are distinguished by an open set. For a \(T_0\) space \(Y\), define its specialization order by \(y\leq_Y z\) if \(y\in\overline{\{z\}}\), and write \(\uparrow_Y y=\{z\in Y:y\leq_Y z\}\). A subset of \(Y\) is saturated if it is the intersection of all open sets containing it. Compactness means that every open cover has a finite subcover, without any Hausdorff assumption. Let \(Q(Y)\) be the set of nonempty compact saturated subsets of \(Y\). A member \(K\in Q(Y)\) is \(k\)-irreducible if, whenever \(K=K_1\cup K_2\) with \(K_1,K_2\in Q(Y)\), one has \(K=K_1\) or \(K=K_2\). Call \(Y\) co-sober if every \(k\)-irreducible member of \(Q(Y)\) equals \(\uparrow_Y y\) for a unique \(y\in Y\). Define the Smyth power space \(P_S(Y)\) to have underlying set \(Q(Y)\) and topology with basis \(\Box U=\{K\in Q(Y):K\subseteq U\}\), where \(U\) ranges over the open subsets of \(Y\). For every co-sober \(T_0\) space \(X\), the Smyth power space \(P_S(X)\) is co-sober.
