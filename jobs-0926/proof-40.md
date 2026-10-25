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


For an odd prime \(p>5\) and an integer \(a\), define the Legendre symbol \(\left(\frac{a}{p}\right)\) to be \(0\) if \(p\mid a\), \(1\) if the residue of \(a\) is a nonzero square modulo \(p\), and \(-1\) otherwise. Put \(n_p=(p-1)/2\), and for \(s\in\{-1,1\}\) define the integer
\[
D_{p,s}=\det\left[(i+s j)\left(\frac{i+s j}{p}\right)\right]_{1\leq i,j\leq n_p}.
\]
For every odd prime \(p>5\) and every sign \(s\in\{-1,1\}\), one has \(p\nmid D_{p,s}\).
