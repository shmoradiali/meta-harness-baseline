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


Let \(Q=\{0,1,2,3,4,5\}\), and let \(Q^5\) denote the set of ordered tuples of length five with entries in \(Q\). There exists a subset \(\mathcal C\subseteq Q^5\) with \(|\mathcal C|\ge 32\) such that
\[
\bigl|\{i\in\{1,2,3,4,5\}:x_i=y_i\}\bigr|\le 1
\qquad\text{for all distinct }x,y\in\mathcal C.
\]
